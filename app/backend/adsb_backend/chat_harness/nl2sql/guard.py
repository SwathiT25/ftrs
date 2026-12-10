"""Fail-closed pglast AST guard for model-generated SQL (plan §8).

``validate(sql, window=(start, end), model_binds=[...])`` returns a ``GuardResult`` (re-printed normalised SQL
with renumbered ``$n`` binds and the ordered bind values) or raises ``GuardError(code)``. Every parse failure,
unknown node type, relation, column, function or operator is a rejection; nothing is "best effort".

Binds: ``$1``/``$2`` are reserved for the server-resolved half-open window and may only appear in the
``<time_col> >= $1 AND <time_col> < $2`` conjuncts of the WHERE clause; ``$3..`` index ``model_binds``. String
literals compared with text columns are lifted into binds by the rewrite; any other model string literal is
rejected (only date_trunc/extract units and the two display time zones are allowed inline).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional

from pglast import ast, parse_sql
from pglast.enums import A_Expr_Kind, BoolExprType, JoinType, LimitOption, SetOperation, SubLinkType
from pglast.parser import ParseError
from pglast.stream import RawStream

from . import catalog as cat

MAX_SQL_CHARS = 4000
MAX_BINDS = 8
MAX_BIND_STR = 64
MAX_DEPTH = 2
MAX_JOINS = 2
MAX_CTES = 3
_CMP = {"=", "<>", "!=", "<", "<=", ">", ">="}
_ALLOWED_CAST = {"int2", "int4", "int8", "float4", "float8", "numeric", "text", "date", "bool"}
_LIFT_BASE = 1000


class GuardError(Exception):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(code)
        self.code = code
        self.detail = detail

    @property
    def repairable(self) -> bool:
        """Parse/column-class problems the one allowed repair attempt may fix (plan §7)."""
        return self.code in {"parse_error", "unknown_column", "ambiguous_column", "select_star", "unknown_relation"}


@dataclass(frozen=True)
class GuardResult:
    sql: str
    binds: tuple
    views: tuple
    fact_views: tuple
    limit: int
    window_used: bool


class _Rel:
    def __init__(self, alias: str, view: Optional[cat.View], cols: dict):
        self.alias, self.view, self.cols = alias, view, cols  # cols: name -> Column | None (lineage unknown)


class _Scope:
    def __init__(self, parent: Optional["_Scope"]):
        self.parent = parent
        self.rels: list = []
        self.out_aliases: set = set()


def _s(nodes) -> list:
    return [n.sval if isinstance(n, ast.String) else None for n in (nodes or ())]


def _bad(code, detail=""):
    raise GuardError(code, detail)


class _Checker:
    def __init__(self, window, model_binds):
        self.window = window
        self.model_binds = list(model_binds)
        self.joins = 0
        self.fact_views: list = []
        self.views: list = []
        self.params: list = []  # (ParamRef node, kind) kind in {"win","model","lift"}
        self.lifted: dict = {}  # fake number -> value
        self.ok_str_ids: set = set()
        self.recognized: set = set()  # id() of time-predicate A_Expr nodes
        self.window_used = False
        self.top_limit = cat.DEFAULT_LIMIT

    # ---- entry ----------------------------------------------------------------
    def top(self, stmt):
        out = self.select(stmt, 0, None, {}, top=True)
        return out

    # ---- SELECT ---------------------------------------------------------------
    def select(self, st, depth, parent, ctes, top=False):
        if not isinstance(st, ast.SelectStmt):
            _bad("not_select")
        if depth > MAX_DEPTH:
            _bad("subquery_depth")
        if st.op != SetOperation.SETOP_NONE:
            _bad("set_operation")
        if st.intoClause is not None:
            _bad("select_into")
        if st.lockingClause:
            _bad("locking_clause")
        if st.windowClause or st.valuesLists or st.groupDistinct:
            _bad("clause_not_allowed")
        if st.limitOffset is not None:
            _bad("offset_not_allowed")
        if st.limitOption not in (LimitOption.LIMIT_OPTION_COUNT, LimitOption.LIMIT_OPTION_DEFAULT):
            _bad("limit_with_ties")
        if st.distinctClause and any(x is not None for x in st.distinctClause):
            _bad("distinct_on")
        ctes = dict(ctes)
        if st.withClause is not None:
            w = st.withClause
            if w.recursive:
                _bad("recursive_cte")
            if len(w.ctes or ()) > MAX_CTES:
                _bad("too_many_ctes")
            for cte in w.ctes or ():
                if not isinstance(cte, ast.CommonTableExpr) or cte.aliascolnames or cte.cterecursive:
                    _bad("cte_not_allowed")
                if cte.ctename in cat.VIEWS or cte.ctename in ctes:
                    _bad("cte_name_conflict")
                ctes[cte.ctename] = self.select(cte.ctequery, depth + 1, None, ctes)
        scope = _Scope(parent)
        if len(st.fromClause or ()) != 1:
            _bad("from_required" if not st.fromClause else "cross_join")
        join_nodes: list = []
        self.from_item(st.fromClause[0], scope, depth, ctes, join_nodes)
        # output aliases (for ORDER BY / GROUP BY / HAVING)
        out_cols: dict = {}
        for rt in st.targetList or ():
            if not isinstance(rt, ast.ResTarget) or rt.indirection:
                _bad("target_not_allowed")
            name = rt.name
            if name is None:
                v = rt.val
                if isinstance(v, ast.ColumnRef):
                    last = v.fields[-1]
                    if isinstance(last, ast.A_Star):
                        _bad("select_star")
                    name = last.sval
                elif isinstance(v, ast.FuncCall):
                    name = v.funcname[-1].sval
                else:
                    _bad("unnamed_expression")
            if name in out_cols:
                _bad("duplicate_output_name", name)
            out_cols[name] = None
            scope.out_aliases.add(name)
        # time predicates first (marks the nodes the generic walk must not treat as free comparisons)
        self.time_predicates(st.whereClause, scope)
        for j in join_nodes:
            self.join_quals(j, scope, depth, ctes)
        lineage = {}
        for rt in st.targetList:
            col = self.expr(rt.val, scope, depth, ctes)
            nm = rt.name or (rt.val.fields[-1].sval if isinstance(rt.val, ast.ColumnRef) else rt.val.funcname[-1].sval)
            lineage[nm] = col
        out_cols = lineage
        if st.whereClause is not None:
            self.expr(st.whereClause, scope, depth, ctes)
        for g in st.groupClause or ():
            self.expr(g, scope, depth, ctes, allow_alias=True)
        if st.havingClause is not None:
            self.expr(st.havingClause, scope, depth, ctes, allow_alias=True)
        for sb in st.sortClause or ():
            if not isinstance(sb, ast.SortBy) or sb.useOp:
                _bad("sort_not_allowed")
            self.expr(sb.node, scope, depth, ctes, allow_alias=True)
        # limit
        if top:
            if st.limitCount is None:
                st.limitCount = ast.A_Const(val=ast.Integer(ival=cat.DEFAULT_LIMIT), isnull=False)
                st.limitOption = LimitOption.LIMIT_OPTION_COUNT
            n = self._int_const(st.limitCount)
            if n < 1:
                _bad("limit_invalid")
            if n > cat.MAX_LIMIT:
                st.limitCount = ast.A_Const(val=ast.Integer(ival=cat.MAX_LIMIT), isnull=False)
                n = cat.MAX_LIMIT
            self.top_limit = n
        elif st.limitCount is not None:
            if self._int_const(st.limitCount) > 10000:
                _bad("limit_too_large")
        return out_cols

    @staticmethod
    def _int_const(node) -> int:
        if isinstance(node, ast.A_Const) and not node.isnull and isinstance(node.val, ast.Integer):
            return int(node.val.ival)
        _bad("limit_not_integer")

    # ---- FROM -----------------------------------------------------------------
    def from_item(self, item, scope, depth, ctes, join_nodes):
        if isinstance(item, ast.RangeVar):
            if item.catalogname is not None:
                _bad("relation_not_allowed")
            name = item.relname
            alias = item.alias.aliasname if item.alias else name
            if item.alias is not None and item.alias.colnames:
                _bad("alias_columns_not_allowed")
            if item.schemaname is None and name in ctes:
                scope.rels.append(_Rel(alias, None, ctes[name]))
                return
            if item.schemaname not in (None, cat.SCHEMA):
                _bad("schema_not_allowed", str(item.schemaname)[:40])
            view = cat.VIEWS.get(name)
            if view is None:
                _bad("unknown_relation", str(name)[:40])
            item.schemaname = cat.SCHEMA  # compiler-owned, schema-qualified name
            cols = {c.name: c for c in view.columns}
            scope.rels.append(_Rel(alias, view, cols))
            self.views.append(view.name)
            if view.fact:
                self.fact_views.append(view.name)
        elif isinstance(item, ast.RangeSubselect):
            if item.lateral or item.alias is None or item.alias.colnames:
                _bad("subselect_not_allowed")
            out = self.select(item.subquery, depth + 1, None, ctes)
            scope.rels.append(_Rel(item.alias.aliasname, None, out))
        elif isinstance(item, ast.JoinExpr):
            self.joins += 1
            if self.joins > MAX_JOINS:
                _bad("too_many_joins")
            if item.jointype not in (JoinType.JOIN_INNER, JoinType.JOIN_LEFT) or item.isNatural or item.usingClause \
                    or item.quals is None or item.alias is not None:
                _bad("join_not_allowed")
            self.from_item(item.larg, scope, depth, ctes, join_nodes)
            self.from_item(item.rarg, scope, depth, ctes, join_nodes)
            join_nodes.append(item)
        else:
            _bad("from_item_not_allowed", type(item).__name__)

    def join_quals(self, j, scope, depth, ctes):
        found = False
        for c in self.conjuncts(j.quals):
            if isinstance(c, ast.A_Expr) and c.kind == A_Expr_Kind.AEXPR_OP and _s(c.name) == ["="] \
                    and isinstance(c.lexpr, ast.ColumnRef) and isinstance(c.rexpr, ast.ColumnRef):
                (ra, ca), (rb, cb) = self.resolve(c.lexpr, scope), self.resolve(c.rexpr, scope)
                if ca is None or cb is None or not cat.join_allowed((ca.view, ca.name), (cb.view, cb.name)):
                    _bad("join_key_not_allowed")
                found = True
        if not found:
            _bad("join_key_required")
        self.expr(j.quals, scope, depth, ctes)

    # ---- time predicates -----------------------------------------------------------
    @staticmethod
    def conjuncts(node):
        if isinstance(node, ast.BoolExpr) and node.boolop == BoolExprType.AND_EXPR:
            out = []
            for a in node.args:
                out.extend(_Checker.conjuncts(a))
            return out
        return [] if node is None else [node]

    def time_predicates(self, where, scope):
        conj = self.conjuncts(where)
        for rel in scope.rels:
            if rel.view is None or not rel.view.fact:
                continue
            tc = rel.view.time_col
            lo = hi = None
            for c in conj:
                if not (isinstance(c, ast.A_Expr) and c.kind == A_Expr_Kind.AEXPR_OP and isinstance(c.lexpr, ast.ColumnRef)
                        and isinstance(c.rexpr, ast.ParamRef)):
                    continue
                try:
                    r, col = self.resolve(c.lexpr, scope)
                except GuardError:
                    continue
                if r is not rel or col is None or col.name != tc:
                    continue
                op = _s(c.name)
                if op == [">="] and c.rexpr.number == 1:
                    lo = c
                elif op == ["<"] and c.rexpr.number == 2:
                    hi = c
            if lo is None or hi is None:
                _bad("time_predicate_missing", rel.view.name)
            for c in (lo, hi):
                self.recognized.add(id(c))
                self.params.append((c.rexpr, "win"))
            if rel.view.require_key and not self.has_key(conj, rel, rel.view.require_key, scope):
                _bad("key_predicate_missing", rel.view.name)
            self.window_used = True
            start, end = self.window
            span = (end - start).days + (end - start).seconds / 86400
            if end <= start:
                _bad("window_invalid")
            if span > rel.view.max_span_days + 1e-9:
                _bad("window_too_large", f"{rel.view.name}<= {rel.view.max_span_days}d")

    def has_key(self, conj, rel, key, scope) -> bool:
        def _lit(x):
            return isinstance(x, ast.ParamRef) or (isinstance(x, ast.A_Const) and not x.isnull and isinstance(x.val, ast.String))
        for c in conj:
            if not (isinstance(c, ast.A_Expr) and isinstance(c.lexpr, ast.ColumnRef)):
                continue
            eq = (c.kind == A_Expr_Kind.AEXPR_OP and _s(c.name) == ["="] and _lit(c.rexpr)) or \
                 (c.kind == A_Expr_Kind.AEXPR_IN and _s(c.name) == ["="] and isinstance(c.rexpr, (tuple, list))
                  and 0 < len(c.rexpr) <= 20 and all(_lit(x) for x in c.rexpr))
            if not eq:
                continue
            try:
                r, col = self.resolve(c.lexpr, scope)
            except GuardError:
                continue
            if r is rel and col is not None and col.name == key:
                return True
        return False

    # ---- columns --------------------------------------------------------------
    def resolve(self, ref, scope, allow_alias=False):
        fields = ref.fields
        if any(isinstance(f, ast.A_Star) for f in fields):
            _bad("select_star")
        names = _s(fields)
        if None in names or len(names) not in (1, 2, 3):
            _bad("column_ref_invalid")
        if len(names) == 3:  # adsb_chat.<view>.<col>: only for an un-aliased catalog view in scope
            if names[0] != cat.SCHEMA:
                _bad("column_ref_invalid")
            sc = scope
            while sc is not None:
                for r in sc.rels:
                    if r.view is not None and r.view.name == names[1] and r.alias == names[1]:
                        if names[2] in r.cols:
                            return (r, r.cols[names[2]])
                        _bad("unknown_column", f"{names[1]}.{names[2]}"[:60])
                sc = sc.parent
            _bad("unknown_column", f"{names[1]}.{names[2]}"[:60])
        if len(names) == 1:
            name = names[0]
            sc = scope
            while sc is not None:
                hits = [(r, r.cols[name]) for r in sc.rels if name in r.cols]
                if len(hits) > 1:
                    _bad("ambiguous_column", name)
                if hits:
                    return hits[0]
                if allow_alias and name in sc.out_aliases:
                    return (None, None)
                sc = sc.parent
            _bad("unknown_column", name[:40])
        alias, name = names
        sc = scope
        while sc is not None:
            for r in sc.rels:
                if r.alias == alias:
                    if name in r.cols:
                        return (r, r.cols[name])
                    _bad("unknown_column", f"{alias}.{name}"[:60])
            sc = sc.parent
        _bad("unknown_column", f"{alias}.{name}"[:60])

    # ---- expressions ----------------------------------------------------------
    def expr(self, n, scope, depth, ctes, allow_alias=False):
        """Validate ``n``; returns the base Column for a bare column reference, else None."""
        rec = lambda x: self.expr(x, scope, depth, ctes, allow_alias)  # noqa: E731
        if isinstance(n, ast.ColumnRef):
            return self.resolve(n, scope, allow_alias)[1]
        if isinstance(n, ast.A_Const):
            self.const(n)
            return None
        if isinstance(n, ast.ParamRef):
            self.param(n)
            return None
        if isinstance(n, ast.A_Expr):
            self.a_expr(n, scope, depth, ctes, allow_alias)
            return None
        if isinstance(n, ast.BoolExpr):
            for a in n.args:
                rec(a)
            return None
        if isinstance(n, ast.FuncCall):
            self.func(n, scope, depth, ctes, allow_alias)
            return None
        if isinstance(n, ast.TypeCast):
            tn = n.typeName
            nm = _s(tn.names)
            if tn.arrayBounds or tn.typmods or nm[-1] not in _ALLOWED_CAST or len(nm) > 2 or (len(nm) == 2 and nm[0] != "pg_catalog"):
                _bad("cast_not_allowed")
            rec(n.arg)
            return None
        if isinstance(n, ast.CaseExpr):
            if n.arg is not None:
                rec(n.arg)
            for w in n.args:
                if not isinstance(w, ast.CaseWhen):
                    _bad("case_not_allowed")
                rec(w.expr)
                rec(w.result)
            if n.defresult is not None:
                rec(n.defresult)
            return None
        if isinstance(n, ast.CoalesceExpr):
            for a in n.args:
                rec(a)
            return None
        if isinstance(n, (ast.NullTest, ast.BooleanTest)):
            rec(n.arg)
            return None
        if isinstance(n, ast.SubLink):
            if n.subLinkType not in (SubLinkType.EXISTS_SUBLINK, SubLinkType.ANY_SUBLINK, SubLinkType.EXPR_SUBLINK):
                _bad("sublink_not_allowed")
            if n.subLinkType == SubLinkType.ANY_SUBLINK:
                if n.testexpr is None or (n.operName and _s(n.operName) != ["="]):
                    _bad("sublink_not_allowed")
                rec(n.testexpr)
            self.select(n.subselect, depth + 1, scope, ctes)
            return None
        _bad("node_not_allowed", type(n).__name__)

    def const(self, n):
        if n.isnull:
            return
        v = n.val
        if isinstance(v, ast.Integer):
            if abs(int(v.ival)) > 10**12:
                _bad("literal_too_large")
        elif isinstance(v, ast.Float):
            if len(v.fval) > 20:
                _bad("literal_too_large")
        elif isinstance(v, ast.Boolean):
            pass
        elif isinstance(v, ast.String):
            if id(n) not in self.ok_str_ids:
                _bad("string_literal_not_allowed")
        else:
            _bad("literal_not_allowed")

    def param(self, n):
        k = n.number
        if k in (1, 2):
            _bad("window_param_misused")  # recognised window predicates never reach the generic walk
        if k >= _LIFT_BASE:
            self.params.append((n, "lift"))
            return
        if k < 3 or k - 3 >= len(self.model_binds):
            _bad("bind_missing", f"${k}")
        self.params.append((n, "model"))

    def a_expr(self, n, scope, depth, ctes, allow_alias):
        rec = lambda x: self.expr(x, scope, depth, ctes, allow_alias)  # noqa: E731
        kind = n.kind
        name = _s(n.name)
        if kind == A_Expr_Kind.AEXPR_OP:
            if len(name) != 1 or name[0] not in cat.OPERATORS:
                _bad("operator_not_allowed", "".join(x or "?" for x in name)[:20])
            if n.lexpr is None and name[0] not in ("-", "+"):
                _bad("operator_not_allowed")
        elif kind in (A_Expr_Kind.AEXPR_IN,):
            if name not in (["="], ["<>"]):
                _bad("operator_not_allowed")
        elif kind in (A_Expr_Kind.AEXPR_LIKE, A_Expr_Kind.AEXPR_ILIKE):
            if len(name) != 1 or name[0] not in ("~~", "~~*", "!~~", "!~~*"):
                _bad("operator_not_allowed")
        elif kind in (A_Expr_Kind.AEXPR_BETWEEN, A_Expr_Kind.AEXPR_NOT_BETWEEN):
            pass
        elif kind in (A_Expr_Kind.AEXPR_DISTINCT, A_Expr_Kind.AEXPR_NOT_DISTINCT):
            pass
        else:
            _bad("operator_not_allowed", kind.name)
        if id(n) in self.recognized:
            rec(n.lexpr)  # the column; the param nodes were registered by time_predicates
            return
        sides = []
        if n.lexpr is not None:
            sides.append(("l", n.lexpr))
        if isinstance(n.rexpr, (tuple, list)):
            sides.extend(("r", x) for x in n.rexpr)
        elif n.rexpr is not None:
            sides.append(("r", n.rexpr))
        cols = {}
        for tag, x in sides:
            cols[id(x)] = self.expr(x, scope, depth, ctes, allow_alias) if not (isinstance(x, ast.A_Const) and not x.isnull
                                                                              and isinstance(x.val, ast.String)) else None
        # time columns / timestamps may only be compared with other columns (window predicates are recognised separately)
        direct = [cols[id(x)] for _, x in sides if isinstance(x, ast.ColumnRef)]
        if any(c is not None and c.type == "ts" for c in direct):
            if kind != A_Expr_Kind.AEXPR_OP or not all(isinstance(x, ast.ColumnRef) for _, x in sides) \
                    or not all(c is not None and c.type == "ts" for c in direct):
                _bad("time_comparison_not_allowed")
        # lift string literals compared with text columns into binds
        text_side = any(c is not None and c.type == "text" for c in direct) or any(
            isinstance(x, ast.FuncCall) and _s(x.funcname)[-1] in ("lower", "upper") for _, x in sides)
        lifted = False
        if kind in (A_Expr_Kind.AEXPR_IN,) and isinstance(n.rexpr, (tuple, list)):
            items = []
            for x in n.rexpr:
                if isinstance(x, ast.A_Const) and not x.isnull and isinstance(x.val, ast.String):
                    if not text_side:
                        _bad("string_literal_not_allowed")
                    items.append(self.lift(x.val.sval))
                    lifted = True
                else:
                    items.append(x)
            if lifted:
                n.rexpr = tuple(items)
        else:
            for attr in ("lexpr", "rexpr"):
                x = getattr(n, attr)
                if isinstance(x, ast.A_Const) and not x.isnull and isinstance(x.val, ast.String):
                    if not text_side or kind in (A_Expr_Kind.AEXPR_BETWEEN, A_Expr_Kind.AEXPR_NOT_BETWEEN):
                        _bad("string_literal_not_allowed")
                    setattr(n, attr, self.lift(x.val.sval))

    def lift(self, value: str):
        if len(value) > MAX_BIND_STR or "\x00" in value:
            _bad("literal_too_long")
        k = _LIFT_BASE + len(self.lifted)
        self.lifted[k] = value
        node = ast.ParamRef(number=k)
        self.params.append((node, "lift"))
        return node

    def func(self, n, scope, depth, ctes, allow_alias):
        names = _s(n.funcname)
        if None in names or len(names) > 2 or (len(names) == 2 and names[0] != "pg_catalog"):
            _bad("function_not_allowed", ".".join(x or "?" for x in names)[:40])
        fn = names[-1]
        is_agg = fn in cat.AGGREGATES
        if fn not in cat.AGGREGATES and fn not in cat.SCALAR_FUNCTIONS:
            _bad("function_not_allowed", fn[:40])
        if n.over is not None or n.agg_order or n.agg_within_group or n.func_variadic:
            _bad("function_form_not_allowed")
        if (n.agg_distinct or n.agg_filter is not None) and not is_agg:
            _bad("function_form_not_allowed")
        if n.agg_star and (fn != "count" or n.args):
            _bad("function_form_not_allowed")
        args = list(n.args or ())
        if fn == "date_trunc":
            if len(args) not in (2, 3):
                _bad("function_arity")
            self.lit_arg(args[0], cat.DATE_TRUNC_UNITS)
            if len(args) == 3:
                self.lit_arg(args[2], cat.TIMEZONES)
        elif fn in ("extract", "date_part"):
            if len(args) != 2:
                _bad("function_arity")
            self.lit_arg(args[0], cat.EXTRACT_FIELDS)
        elif fn == "timezone":
            if len(args) != 2:
                _bad("function_arity")
            self.lit_arg(args[0], cat.TIMEZONES)
        elif fn in ("lower", "upper", "abs") and len(args) != 1:
            _bad("function_arity")
        elif fn == "round" and len(args) not in (1, 2):
            _bad("function_arity")
        elif is_agg and fn != "count" and len(args) != 1:
            _bad("function_arity")
        elif fn == "count" and not n.agg_star and len(args) != 1:
            _bad("function_arity")
        for a in args:
            self.expr(a, scope, depth, ctes, allow_alias)
        if n.agg_filter is not None:
            self.expr(n.agg_filter, scope, depth, ctes, allow_alias)

    def lit_arg(self, a, allowed):
        if not (isinstance(a, ast.A_Const) and not a.isnull and isinstance(a.val, ast.String)) or a.val.sval not in allowed:
            _bad("function_literal_not_allowed")
        self.ok_str_ids.add(id(a))


def _check_binds(binds) -> list:
    if not isinstance(binds, (list, tuple)) or len(binds) > MAX_BINDS:
        _bad("binds_invalid")
    for b in binds:
        if isinstance(b, bool) or b is None or isinstance(b, float):
            continue
        if isinstance(b, int):
            if abs(b) > 10**12:
                _bad("binds_invalid")
        elif isinstance(b, str):
            if len(b) > MAX_BIND_STR or "\x00" in b:
                _bad("binds_invalid")
        else:
            _bad("binds_invalid")
    return list(binds)


def validate(sql: str, *, window: tuple, model_binds=()) -> GuardResult:
    """Validate and normalise ``sql``. ``window`` = (start, end) aware datetimes from the server's resolver."""
    if not isinstance(sql, str) or not sql.strip():
        _bad("empty_sql")
    if len(sql) > MAX_SQL_CHARS:
        _bad("sql_too_long")
    if not sql.isascii() or "\x00" in sql:
        _bad("non_ascii_sql")
    start, end = window
    if not (isinstance(start, datetime) and isinstance(end, datetime)) or start.tzinfo is None or end.tzinfo is None:
        _bad("window_invalid")
    binds_in = _check_binds(model_binds)
    try:
        stmts = parse_sql(sql)
    except ParseError as exc:
        _bad("parse_error", str(exc)[:120])
    except Exception:
        _bad("parse_error")
    if len(stmts) != 1:
        _bad("multiple_statements")
    stmt = stmts[0].stmt
    if not isinstance(stmt, ast.SelectStmt):
        _bad("not_select")
    chk = _Checker(window, binds_in)
    chk.top(stmt)
    # renumber: window params -> $1,$2 (when used); other binds in first-appearance order
    base = 2 if chk.window_used else 0
    mapping: dict = {}
    values: list = []
    for node, kind in chk.params:
        if kind == "win":
            continue
        key = node.number
        if key not in mapping:
            mapping[key] = base + len(values) + 1
            values.append(chk.lifted[key] if key >= _LIFT_BASE else binds_in[key - 3])
    seen = set()
    for node, kind in chk.params:
        if id(node) in seen:
            continue
        seen.add(id(node))
        if kind != "win":
            node.number = mapping[node.number]
    binds = ([start, end] if chk.window_used else []) + values
    out = RawStream()(stmts[0])
    try:
        again = parse_sql(out)
    except Exception:
        _bad("normalise_failed")
    if len(again) != 1 or not isinstance(again[0].stmt, ast.SelectStmt):
        _bad("normalise_failed")
    return GuardResult(out, tuple(binds), tuple(dict.fromkeys(chk.views)), tuple(dict.fromkeys(chk.fact_views)),
                       chk.top_limit, chk.window_used)

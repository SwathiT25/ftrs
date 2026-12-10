"""Static shape tests for API endpoints (source-code analysis).

Verifies:
- Social QueryResponse has all required fields
- Social SessionHistoryResponse has all required fields (backward compat)
- Social SessionDeleteResponse shape
- News ChatResponse shape
- News SessionHistoryResponse shape
- News TurnCitationsResponse shape
- News SessionDeleteResponse shape
"""

import ast
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))


def read_source(filename):
    base = os.path.join(os.path.dirname(__file__), '..', '..', filename)
    with open(base, 'r') as f:
        return f.read()


def test_social_query_response_fields():
    """QueryResponse has all required response fields."""
    code = read_source('backend/app/api.py')
    assert 'class QueryResponse(BaseModel)' in code
    assert 'success: bool' in code
    assert 'session_id: str' in code
    assert 'answer: str | None' in code
    assert 'citations: list[dict]' in code
    assert 'elapsed_seconds: float' in code
    assert 'needs_analysis: bool | None' in code
    assert 'revisions_made: list[str]' in code
    assert 'notable_quotes: list[dict]' in code
    assert 'volume_trend: dict | None' in code
    assert 'error: str | None' in code
    assert 'error_id: str | None' in code


def test_social_history_response_fields():
    """SessionHistoryResponse has messages, citations, notable_quotes."""
    code = read_source('backend/app/api.py')
    assert 'class SessionHistoryResponse(BaseModel)' in code
    assert 'session_id: str' in code
    assert 'turn_count: int' in code
    assert 'messages: list' in code
    assert 'citations: dict[str, list[dict]]' in code
    assert 'notable_quotes: dict[str, list[dict]]' in code
    assert 'class SessionHistoryMessage(BaseModel)' in code
    assert 'role: str' in code
    assert 'content: str' in code
    assert 'turn_id: str' in code


def test_social_delete_response():
    """SessionDeleteResponse has session_id and cleared."""
    code = read_source('backend/app/api.py')
    assert 'class SessionDeleteResponse(BaseModel)' in code
    assert 'session_id: str' in code
    assert 'cleared: bool' in code


def test_news_chat_response_fields():
    """ChatResponse has all required fields."""
    code = read_source('backend/news_backend/schemas/chat.py')
    assert 'class ChatResponse(BaseModel)' in code
    assert 'session_id: str' in code
    assert 'turn_id' in code
    assert 'query: str' in code
    assert 'answer: str' in code
    assert 'citations: list[CitationOut]' in code
    assert 'timestamp: str' in code


def test_news_history_response_fields():
    """SessionHistoryResponse has session_id, turn_count, turns."""
    code = read_source('backend/news_backend/schemas/chat.py')
    assert 'class SessionHistoryResponse(BaseModel)' in code
    assert 'session_id: str' in code
    assert 'turn_count: int' in code
    assert 'turns: list[ConversationTurnOut]' in code


def test_news_turn_citations_response():
    """TurnCitationsResponse has session_id, turn_id, citations."""
    code = read_source('backend/news_backend/schemas/chat.py')
    assert 'class TurnCitationsResponse(BaseModel)' in code
    assert 'session_id: str' in code
    assert 'turn_id: str' in code
    assert 'citations: list[CitationOut]' in code


def test_news_delete_response():
    """SessionDeleteResponse has session_id and cleared."""
    code = read_source('backend/news_backend/schemas/chat.py')
    assert 'class SessionDeleteResponse(BaseModel)' in code
    assert 'session_id: str' in code
    assert 'cleared: bool' in code


def test_news_conversation_turn_out():
    """ConversationTurnOut has turn_id, submitted_query, resolved_query."""
    code = read_source('backend/news_backend/schemas/chat.py')
    assert 'class ConversationTurnOut(BaseModel)' in code
    assert 'turn_id: str' in code
    assert 'submitted_query: str' in code
    assert 'resolved_query: str' in code
    assert 'answer_outline' in code


def test_news_schema_import_not_memory_capsule():
    """Chat router imports schemas from schemas.chat, not memory_capsule."""
    code = read_source('backend/news_backend/routers/chat.py')
    # Should NOT import CapsuleSourceRefOut from memory_capsule
    assert 'from rag_pipeline_updated.memory_capsule' not in code
    # Should import from schemas.chat
    assert 'from ..schemas.chat import' in code

# --------------------------------------------------------------------------- #
# Login / RBAC surface
# --------------------------------------------------------------------------- #


def test_user_out_shape():
    """UserOut carries the fields the frontend table renders."""
    code = read_source('backend/news_backend/schemas/users.py')
    assert 'class UserOut(BaseModel)' in code
    for field in ('id: int', 'username: str', 'full_name: str',
                  'is_active: bool', 'created_at: str', 'updated_at: str'):
        assert field in code, f'UserOut missing {field}'
    assert 'role: Literal["admin", "user"]' in code


def test_user_request_shapes():
    code = read_source('backend/news_backend/schemas/users.py')
    assert 'class UserListResponse(BaseModel)' in code
    assert 'class CreateUserRequest(BaseModel)' in code
    assert 'class UpdateUserRequest(BaseModel)' in code
    assert 'class ResetPasswordRequest(BaseModel)' in code
    assert 'class UserDeleteResponse(BaseModel)' in code


def test_no_response_model_exposes_a_password():
    """password_hash must never reach a client, in either schema module."""
    for module in ('backend/news_backend/schemas/users.py',
                   'backend/news_backend/schemas/auth.py'):
        assert 'password_hash' not in read_source(module), module


def test_login_response_shape():
    code = read_source('backend/news_backend/schemas/auth.py')
    assert 'class LoginRequest(BaseModel)' in code
    assert 'class LoginResponse(BaseModel)' in code
    assert 'access_token: str' in code
    assert 'expires_in: int' in code
    assert 'user: UserOut' in code


def test_users_router_is_admin_guarded():
    """The guard lives on the APIRouter so a new route cannot forget it."""
    code = read_source('backend/news_backend/routers/users.py')
    assert 'dependencies=[Depends(require_admin)]' in code
    router_line = [l for l in code.splitlines() if l.startswith('router = APIRouter')]
    assert router_line and 'require_admin' in router_line[0]


def test_users_router_declares_every_endpoint():
    code = read_source('backend/news_backend/routers/users.py')
    for route in ('@router.get("/api/users"', '@router.post("/api/users"',
                  '@router.get("/api/users/{user_id}"',
                  '@router.patch("/api/users/{user_id}"',
                  '@router.post("/api/users/{user_id}/password"',
                  '@router.delete("/api/users/{user_id}"'):
        assert route in code, f'missing route {route}'


def test_users_router_guards_lockout():
    """Self-demotion and last-admin removal must stay blocked."""
    code = read_source('backend/news_backend/routers/users.py')
    assert 'self_modification' in code
    assert 'last_admin' in code
    assert 'count_active_admins' in code


def test_login_endpoint_is_public():
    """/api/auth/login must never require a token - nothing could ever log in."""
    code = read_source('backend/news_backend/routers/auth.py')
    assert '/api/auth/login' in code
    assert '/api/auth/me' in code
    assert 'require_admin' not in code
    login_decorator = code.split('@router.post("/api/auth/login"')[1].split(')')[0]
    assert 'Depends' not in login_decorator


def test_login_does_not_leak_which_half_of_the_credentials_was_wrong():
    code = read_source('backend/news_backend/routers/auth.py')
    assert 'invalid_credentials' in code
    # The constant-time comparison against a dummy hash is what stops login
    # from being a username oracle.
    assert 'DUMMY_HASH' in code


def test_user_store_uses_parameterised_sql_only():
    code = read_source('backend/auth/user_store.py')
    assert '%s' in code
    assert 'UniqueViolation' in code
    # No f-string or .format() interpolation of values into a SQL string.
    assert 'execute(f"' not in code
    assert '.format(' not in code


def test_user_store_is_synchronous():
    """The store blocks; routers are responsible for asyncio.to_thread."""
    code = read_source('backend/auth/user_store.py')
    assert 'import asyncio' not in code
    assert 'async def' not in code


def test_store_calls_are_offloaded_from_the_event_loop():
    for module in ('backend/news_backend/routers/users.py',
                   'backend/news_backend/routers/auth.py'):
        code = read_source(module)
        assert 'asyncio.to_thread' in code, module


def test_security_module_has_no_db_or_web_dependency():
    """Keeps auth/security.py importable in offline tests.

    Checks import statements rather than the whole file, since the module
    docstring names both packages while explaining why it avoids them.
    """
    imports = [
        line for line in read_source('backend/auth/security.py').splitlines()
        if line.startswith(('import ', 'from '))
    ]
    for banned in ('psycopg2', 'fastapi'):
        assert not any(banned in line for line in imports), banned


def test_passwords_are_hashed_not_stored():
    code = read_source('backend/auth/security.py')
    assert 'pbkdf2_hmac' in code
    assert 'compare_digest' in code
    # Explicit single algorithm: never None, never read from the token header.
    assert 'algorithms=[JWT_ALGORITHM]' in code


def test_no_hardcoded_credentials_in_the_auth_layer():
    """Every secret comes from app.config, which reads the environment."""
    for module in ('backend/auth/security.py', 'backend/auth/user_store.py',
                   'backend/auth/deps.py'):
        code = read_source(module)
        assert 'password="' not in code, module
        assert "password='" not in code, module


def test_authenticated_routes_are_guarded_on_both_apps():
    social = read_source('backend/app/api.py')
    social_routes = _route_nodes(ast.parse(social), 'app')
    expected_social_user_routes = {
        ('POST', '/api/query'),
        ('GET', '/api/social/sessions/{session_id}/history'),
        ('DELETE', '/api/social/sessions/{session_id}'),
        ('DELETE', '/api/social/sessions/{session_id}/turns/{turn_id}'),
    }
    guarded_social_routes = {
        key for key, node in social_routes.items()
        if any(_has_require_user_dependency(decorator) for decorator in node.decorator_list)
    }
    assert guarded_social_routes == expected_social_user_routes
    # /health must stay open: docker-compose healthchecks it.
    assert ('GET', '/health') in social_routes
    assert not any(
        _has_require_user_dependency(decorator)
        for decorator in social_routes[('GET', '/health')].decorator_list
    )

    chat = read_source('backend/news_backend/routers/chat.py')
    chat_tree = ast.parse(chat)
    router_assignment = next(
        node for node in chat_tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == 'router' for target in node.targets)
    )
    module_guards = [
        node for node in ast.walk(router_assignment.value)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == 'require_module_access'
    ]
    assert len(module_guards) == 1
    assert [arg.value for arg in module_guards[0].args if isinstance(arg, ast.Constant)] == ['news-media']

    news_routes = _route_nodes(chat_tree, 'router')
    expected_news_chat_routes = {
        ('POST', '/api/chat'),
        ('GET', '/api/sessions'),
        ('GET', '/api/sessions/{session_id}/history'),
        ('GET', '/api/sessions/{session_id}/turns/{turn_id}/citations'),
        ('DELETE', '/api/sessions/{session_id}'),
        ('DELETE', '/api/sessions/{session_id}/turns/{turn_id}'),
    }
    assert expected_news_chat_routes <= news_routes.keys()
    # Router-level module permission does not replace the current-user
    # dependency needed by ownership-scoped handler logic.
    for route_key in expected_news_chat_routes:
        handler = news_routes[route_key]
        default_args = {
            arg.arg: default
            for arg, default in zip(handler.args.args[-len(handler.args.defaults):], handler.args.defaults)
        }
        user_default = default_args.get('user')
        assert (
            isinstance(user_default, ast.Call)
            and isinstance(user_default.func, ast.Name)
            and user_default.func.id == 'Depends'
            and user_default.args
            and isinstance(user_default.args[0], ast.Name)
            and user_default.args[0].id == 'require_user'
        ), f'{route_key} must retain its authenticated user dependency'


def _route_nodes(tree, receiver):
    routes = {}
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            if not isinstance(decorator, ast.Call) or not isinstance(decorator.func, ast.Attribute):
                continue
            owner = decorator.func.value
            if not isinstance(owner, ast.Name) or owner.id != receiver or not decorator.args:
                continue
            path = decorator.args[0]
            if isinstance(path, ast.Constant) and isinstance(path.value, str):
                routes[(decorator.func.attr.upper(), path.value)] = node
    return routes


def _has_require_user_dependency(decorator):
    if not isinstance(decorator, ast.Call):
        return False
    for keyword in decorator.keywords:
        if keyword.arg != 'dependencies':
            continue
        for node in ast.walk(keyword.value):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == 'Depends'
                and node.args
                and isinstance(node.args[0], ast.Name)
                and node.args[0].id == 'require_user'
            ):
                return True
    return False


def test_main_applies_the_user_schema_and_registers_the_routers():
    code = read_source('backend/news_backend/main.py')
    assert 'ensure_user_schema' in code
    assert 'seed_bootstrap_admin' in code
    assert 'set_auth_ready' in code
    assert 'app.include_router(auth.router)' in code
    assert 'app.include_router(users.router)' in code


def test_migration_is_applied_before_serving():
    """A missing app_users table must surface as 503, not a raw 500."""
    code = read_source('backend/auth/deps.py')
    assert 'require_auth_ready' in code
    assert 'service_unavailable' in code


def test_dockerfile_ships_the_auth_package():
    """Both child apps import it, so a missing COPY breaks the image on boot."""
    code = read_source('backend/Dockerfile')
    assert 'COPY auth ./auth' in code

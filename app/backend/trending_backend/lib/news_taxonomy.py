"""Shared taxonomy path assignment for News stories and dashboard views."""
import pandas as pd

PATH_COLUMNS = ["domain", "topic", "category", "subtopic", "tax_status", "n_labelled", "domain_share"]


def assign_paths(frame: pd.DataFrame, key: str, min_agreement: float = 0.5) -> pd.DataFrame:
    id_col = key
    out = pd.DataFrame(index=pd.Index(sorted(frame[id_col].dropna().unique()), name=id_col))
    if not len(out):
        return pd.DataFrame(columns=[id_col] + PATH_COLUMNS).set_index(id_col)
    rows = []
    for ident, group in frame.groupby(id_col, sort=True):
        labelled = group[group[[c for c in ("domain_id", "topic_id", "category_id", "subtopic_id") if c in group]].notna().any(axis=1)]
        values = {}
        n = int(len(labelled))
        for level, col in (("domain", "domain_id"), ("topic", "topic_id"), ("category", "category_id"), ("subtopic", "subtopic_id")):
            if col not in labelled or not n:
                values[level] = None
                continue
            counts = labelled[col].dropna().value_counts()
            winner = counts.index[0] if len(counts) else None
            values[level] = winner if winner is not None and counts.iloc[0] / n > min_agreement else None
        domain_share = float(labelled["domain_id"].value_counts(normalize=True).iloc[0]) if n and "domain_id" in labelled else 0.0
        status = "assigned" if n and values["domain"] and values["topic"] else ("mixed" if n else "unlabelled")
        if status != "assigned":
            values = {level: None for level in values}
        rows.append({id_col: ident, "domain": values["domain"], "topic": values["topic"], "category": values["category"],
                     "subtopic": values["subtopic"], "tax_status": status, "n_labelled": n, "domain_share": domain_share})
    return pd.DataFrame(rows).set_index(id_col)

#!/usr/bin/env python3
"""What readers said about the bell's stories (thumbs up / down and the reasons). Read-only: it only SELECTs from our table bell_feedback.

  python scripts/news_feedback_report.py [--days 30] [--csv out.csv]

In the container:  docker exec news-dashboard python scripts/news_feedback_report.py --days 14
Each reason points to a different fix: wrong_country -> location scoring, duplicate -> clustering / chain merging, bad_summary -> the summary prompt,
not_important / not_trending -> ranking weights; other -> read the comments. Nothing reads this table automatically; the ranking is changed by hand, after looking at enough votes.
"""
import argparse
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import news_feedback as FB  # noqa: E402
from lib.news_store import Store  # noqa: E402


def table(df: pd.DataFrame, by: str, minimum: int = 1) -> str:
    g = df.groupby(by, dropna=False).agg(votes=("vote", "size"), up=("vote", lambda v: int((v > 0).sum())), down=("vote", lambda v: int((v < 0).sum())))
    g["down_%"] = (100 * g["down"] / g["votes"]).round(0).astype(int)
    return g[g["votes"] >= minimum].sort_values("votes", ascending=False).to_string()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--csv")
    a = ap.parse_args()
    with Store(read_only=True) as st:
        if not st.scalar("SELECT to_regclass('bell_feedback') IS NOT NULL"):
            print("No feedback yet (the table is created with the first vote).")
            return 0
        df = st.df("SELECT * FROM bell_feedback WHERE day >= current_date - ? ORDER BY updated_at DESC", [a.days])
    if a.csv:
        df.to_csv(a.csv, index=False)
    if df.empty:
        print(f"No votes in the last {a.days} days.")
        return 0
    df["rank_group"] = pd.cut(df["rank"], [0, 3, 6, 10, 99], labels=["1-3", "4-6", "7-10", "11+"]).astype(object).fillna("(story had left the list)")
    print(f"Votes in the last {a.days} days: {len(df)} from {df['user_key'].nunique()} readers on {df['story_id'].nunique()} stories; "
          f"{int((df['vote'] > 0).sum())} up, {int((df['vote'] < 0).sum())} down\n")
    down = df[df["vote"] < 0]
    if len(down):
        rs = pd.Series([r for x in down["reasons"].dropna() for r in x.split("|")]).value_counts()
        print("Why 👎 (a vote can give several reasons; %d of %d gave none):" % (int(down["reasons"].isna().sum()), len(down)))
        for r, n in rs.items():
            print(f"  {FB.LABELS.get(r, r):<24}{n}")
        print()
    for title, col in (("By country", "country"), ("By rank in the bell", "rank_group"), ("By phase", "phase"), ("By how the summary was made", "summary_by"), ("By keyword", "keyword")):
        if df[col].notna().any():
            print(title + "\n" + table(df, col) + "\n")
    said = df[df["comment"].notna() & (df["comment"].astype(str).str.len() > 0)] if "comment" in df else df.iloc[0:0]
    if len(said):
        print(f"What readers wrote ({len(said)}, newest first)")
        for r in said.head(20).itertuples():
            print(f"  [{r.country or '-'}] {str(r.title)[:60]}: {r.comment}")
        print()
    worst = df.groupby(["story_id", "title"]).agg(down=("vote", lambda v: int((v < 0).sum())), up=("vote", lambda v: int((v > 0).sum())))
    worst = worst[worst["down"] > 0].sort_values(["down", "up"], ascending=[False, True]).head(10)
    if len(worst):
        print("Stories with the most 👎\n" + worst.to_string())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

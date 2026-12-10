"""Row-wise export of ONE person's messages (or everyone, one file each).

  python src/export_by_user.py --user RMN      -> by_user/RMN.json + RMN.jsonl
  python src/export_by_user.py --all           -> one pair of files per sender
  python src/export_by_user.py --list          -> senders and message counts

.json  = {"username":..., "count":..., "messages":[...]}   (same record format)
.jsonl = ONE MESSAGE PER LINE (row-wise)
Reads all_data.json only; never changes it."""
import argparse, json, re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "all_data.json"
OUT = ROOT / "by_user"


def safe_name(name):
    return re.sub(r'[\\/:*?"<>|\s]+', "_", name or "unknown")


def export(username, rows):
    OUT.mkdir(exist_ok=True)
    stem = OUT / safe_name(username)
    stem.with_suffix(".json").write_text(
        json.dumps({"username": username, "count": len(rows), "messages": rows},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    with open(stem.with_suffix(".jsonl"), "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"{username}: {len(rows)} rows -> {stem.name}.json / .jsonl")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--user"); ap.add_argument("--all", action="store_true")
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args()
    import sys; sys.path.insert(0, str(ROOT / "src"))
    import storage
    msgs = storage.load_database(None, "")["messages"]   # reads SQLite
    counts = Counter(m.get("username") for m in msgs)
    if a.list or not (a.user or a.all):
        for name, n in counts.most_common():
            print(f"{name}: {n}")
        return
    for name in ([a.user] if a.user else counts):
        rows = [m for m in msgs if m.get("username") == name]
        if not rows:
            raise SystemExit(f"No messages found for '{name}'. Use --list to see names.")
        export(name, rows)


if __name__ == "__main__":
    main()

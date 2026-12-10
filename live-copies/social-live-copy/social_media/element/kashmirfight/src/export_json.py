"""DB -> JSON (same flat record format as the old all_data.json).

  python src/export_json.py                  -> all_data.json (all rooms)
  python src/export_json.py --room KashmirFight --out kf.json
"""
import argparse, json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
import storage


def load_messages(room=None):
    msgs = storage.load_database(None, room or "")["messages"]
    return [m for m in msgs if not room or (m.get("room_name") or "").casefold() == room.casefold()]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--room"); ap.add_argument("--out", type=Path, default=ROOT / "all_data.json")
    a = ap.parse_args()
    msgs = load_messages(a.room)
    a.out.write_text(json.dumps(msgs, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Wrote {len(msgs)} messages -> {a.out}")


if __name__ == "__main__":
    main()
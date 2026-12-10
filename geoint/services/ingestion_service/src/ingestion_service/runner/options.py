"""What a caller may ask of a run. Every feed publishes its options; the control API validates a request against them before it is queued,
so a typo never becomes a silent no-op and a feed never has to defend against odd input."""
from __future__ import annotations

from datetime import date
from typing import Any

COMMON: dict[str, dict[str, Any]] = {
    "quiet": {"type": "bool", "help": "store what is found but raise no alerts and send no e-mail (a back-fill is quiet by default)"},
    "dry_run": {"type": "bool", "help": "read and report what would be delivered, deliver nothing"},
    "hours": {"type": "float", "min": 0.01, "max": 24 * 366, "help": "look this many hours back instead of since the last success"},
}


def spec_for(feed_options: "dict[str, dict[str, Any]] | None") -> dict[str, dict[str, Any]]:
    return {**COMMON, **(feed_options or {})}


def validate(spec: "dict[str, dict[str, Any]]", given: "dict[str, Any] | None") -> dict[str, Any]:
    """Returns the cleaned options. Raises ValueError with a plain sentence for the first problem."""
    out: dict[str, Any] = {}
    for key, value in (given or {}).items():
        if key not in spec:
            raise ValueError(f"unknown option {key!r}; allowed: {', '.join(sorted(spec))}")
        s = spec[key]
        t = s["type"]
        try:
            if t == "bool":
                if not isinstance(value, bool):
                    raise ValueError("must be true or false")
                v: Any = value
            elif t in ("int", "float"):
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ValueError("must be a number")
                v = int(value) if t == "int" else float(value)
                if "min" in s and v < s["min"]:
                    raise ValueError(f"must be at least {s['min']}")
                if "max" in s and v > s["max"]:
                    raise ValueError(f"must be at most {s['max']}")
            elif t == "date":
                v = date.fromisoformat(str(value)).isoformat()
            elif t == "int_list":
                if not isinstance(value, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in value) or len(value) > 5000:
                    raise ValueError("must be a list of whole numbers")
                v = [int(i) for i in value]
            elif t == "str_list":
                if not isinstance(value, list) or not all(isinstance(i, str) and 0 < len(i) <= 200 for i in value) or len(value) > 2000:
                    raise ValueError("must be a list of short texts")
                v = [str(i) for i in value]
            elif t == "str":
                if not isinstance(value, str) or len(value) > int(s.get("max_len", 500)):
                    raise ValueError("must be a short text" if int(s.get("max_len", 500)) <= 500 else f"must be text of at most {int(s.get('max_len'))} characters")
                if "choices" in s and value not in s["choices"]:
                    raise ValueError(f"must be one of {', '.join(s['choices'])}")
                v = value
            else:  # pragma: no cover - a spec error is a programming error
                raise ValueError(f"unsupported option type {t}")
        except (ValueError, TypeError) as exc:
            raise ValueError(f"option {key!r} {exc}") from exc
        out[key] = v
    return out

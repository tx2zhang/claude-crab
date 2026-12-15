"""Claude Code status line: saves the real plan usage (5-hour session and
weekly %, with reset times) for the pet's usage panel, and prints a short
status line. Claude Code passes this JSON on stdin after each reply."""
import json
import os
import sys
import time
from pathlib import Path

OUT = Path(__file__).parent / "state" / "rate_limits.json"


def main():
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
    except Exception:
        data = {}
    rl = data.get("rate_limits") or {}
    if rl:
        try:
            OUT.parent.mkdir(parents=True, exist_ok=True)
            tmp = OUT.with_suffix(".tmp")
            tmp.write_text(json.dumps({"captured_at": time.time(),
                                       "five_hour": rl.get("five_hour"),
                                       "seven_day": rl.get("seven_day")}), encoding="utf-8")
            os.replace(tmp, OUT)
        except Exception:
            pass
    parts = [((data.get("model") or {}).get("display_name")) or "Claude"]
    for key, label in (("five_hour", "session"), ("seven_day", "week")):
        w = rl.get(key)
        if w and w.get("used_percentage") is not None:
            parts.append(f"{label} {round(w['used_percentage'])}%")
    sys.stdout.reconfigure(encoding="utf-8")
    print(" · ".join(parts))


if __name__ == "__main__":
    main()

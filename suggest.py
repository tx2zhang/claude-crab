"""Ask Claude what to do today, for the crow's Tasks panel.

  python suggest.py          -> writes state/suggestions.json

Builds a short brief from the open task cards (state/tasks.json), cards
waiting to be created (tasks_queue.json) and the last few days of Claude
chats, then runs the Claude CLI headless (no hooks, no tools, no saved
session) and asks for up to 3 picks, each with why and how.

The daily Notion check-in also writes suggestions.json directly, with more
context (card descriptions, Notion state). This script is the on-demand
refresh behind the crow's refresh button.
"""

import json
import re
import subprocess
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATE = HERE / "state"
OUT = STATE / "suggestions.json"
CLAUDE = Path.home() / ".local" / "bin" / "claude.exe"
MODEL = "claude-sonnet-5-5"
MARKER = "[crow-suggest]"   # session_digest skips prompts that start with this


def _read(p, default):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return default


_SECRET_KV = re.compile(r"\b[\w-]*(token|key|secret|password|passwd|pwd)[\w-]*\s*[=:]\s*\S+", re.I)
_LONG_BLOB = re.compile(r"[A-Za-z0-9+/_=-]{24,}")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def redact(text):
    """Strip anything that looks like a credential, key or email."""
    text = _SECRET_KV.sub("[redacted]", text)
    text = _EMAIL.sub("[email]", text)
    return _LONG_BLOB.sub("[redacted]", text)


def recent_chats(days=3, limit=12):
    """Titles + first asks of Claude chats active in the last few days."""
    try:
        sys.path.insert(0, str(Path.home() / ".claude" / "notion-checkin"))
        import session_digest as sd
    except Exception:
        return []
    since = time.time() - days * 86400
    out = []
    for p in sd.PROJECTS.glob("*/*.jsonl"):
        if p.stat().st_mtime <= since:
            continue
        try:
            s = sd.scan(p)
        except Exception:
            continue
        if s["skip"] or not s["prompts"]:
            continue
        if any(pr.startswith(MARKER) for pr in s["prompts"][:1]):
            continue
        asks = [redact(pr[:160]) for pr in s["prompts"] if not pr.startswith("<")][-3:]
        out.append((s["last_active"] or "", redact(s["title"] or s["prompts"][0][:60]), asks))
    out.sort(reverse=True)
    return out[:limit]


def brief():
    today = date.today()
    cache = _read(STATE / "tasks.json", {})
    lines = [f"Today is {today.isoformat()} ({today.strftime('%A')})."]
    lines.append("\nOPEN TASK CARDS (status, started, title, notes):")
    for t in cache.get("tasks", []):
        if (t.get("snoozed_until") or "") > today.isoformat():
            continue
        note = redact((t.get("desc") or "").replace("\n", " ")[:200])
        lines.append(f"- [{t.get('status')}] {t.get('started') or '?'} | {t.get('title')}"
                     f" | id={t.get('id')}" + (f" | {note}" if note else ""))
    for q in _read(STATE / "tasks_queue.json", []):
        if q.get("op") == "create":
            lines.append(f"- [new, not synced] {q.get('title')}"
                         + (f" | assigned by {q['assigned_by_name']}" if q.get("assigned_by_name") else "")
                         + (f" | {q['description'][:200]}" if q.get("description") else ""))
    asks = _read(STATE / "chat_asks.json", {}).get("items") or []
    if asks:
        lines.append("\nASKED OF THE USER IN GOOGLE CHAT (unanswered, newest first):")
        for a in asks[:8]:
            lines.append(f"- {(a.get('at') or '')[:10]} {a.get('from')}"
                         + (f" in {a['where']}" if a.get("where") else "")
                         + f": {redact(a.get('text') or '')[:200]}")
    chats = recent_chats()
    if chats:
        lines.append("\nRECENT CLAUDE CHATS (most recent first: title, last asks):")
        for la, title, prompts in chats:
            lines.append(f"- {la[:10]} {title}: " + " / ".join(prompts))
    return "\n".join(lines)


PROMPT = MARKER + """ You are the user's desk-pet crow. {about} Look at their open task cards and recent work, and
pick what they should do TODAY: at most 3 things, most important first.
Prefer things that unblock others, things waiting on a small decision or a
sign-in, things a CEO asked for, and work already half done. Skip cards that
look stale unless they block something.

For each pick give:
- title: short imperative, max 6 words (e.g. "Finish the CEO deck")
- why: one short line, max 12 words
- steps: 2 to 4 concrete steps, each max 14 words, plain words
- task_id: the card id it belongs to, or null

Plain casual words. No em dashes. No hype. Never invent facts that aren't in
the brief. Reply with ONLY this JSON, nothing else:
{"intro": "<max 8 words, the crow talking>", "items": [{"title": "", "why": "", "steps": [""], "task_id": null}]}

BRIEF:
"""


def ask_claude(text):
    r = subprocess.run(
        [str(CLAUDE), "-p", "--model", MODEL, "--setting-sources", "project",
         "--no-session-persistence", "--tools", "", "--output-format", "text"],
        input=text, capture_output=True, text=True, encoding="utf-8",
        timeout=180, cwd=str(HERE),
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode != 0:
        msg = (r.stderr or r.stdout or "").strip().splitlines()
        raise RuntimeError(msg[-1] if msg else f"claude exited {r.returncode}")
    m = re.search(r"\{.*\}", r.stdout, re.S)
    if not m:
        raise RuntimeError("no JSON in reply")
    return json.loads(m.group(0))


def write(data, source):
    items = []
    for it in (data.get("items") or [])[:3]:
        if not it.get("title"):
            continue
        items.append({"title": str(it["title"])[:60], "why": str(it.get("why") or "")[:120],
                      "steps": [str(s)[:140] for s in (it.get("steps") or [])][:4],
                      "task_id": it.get("task_id")})
    out = {"generated_at": time.time(), "date": date.today().isoformat(), "source": source,
           "intro": str(data.get("intro") or "Here's today")[:60], "items": items}
    STATE.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(OUT)
    return out


def main():
    try:
        about = _read(STATE / "tasks_config.json", {}).get("about_me") or ""
        data = ask_claude(PROMPT.replace("{about}", about).replace("  ", " ") + brief())
    except Exception as e:
        err = str(e)
        if "auth" in err.lower() or "login" in err.lower() or "oauth" in err.lower():
            err = "Claude CLI is signed out"
        prev = _read(OUT, {})
        prev["error"] = err[:80]
        prev["error_at"] = time.time()
        STATE.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps(prev, indent=1, ensure_ascii=False), encoding="utf-8")
        print("error:", err)
        sys.exit(1)
    print(json.dumps(write(data, "crow"), indent=1, ensure_ascii=False))


if __name__ == "__main__":
    if "--brief" in sys.argv:
        print(brief())
    else:
        main()

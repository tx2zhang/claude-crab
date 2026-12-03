"""Turn a Google Chat ask into a proper task: real title, real context.

  python chat_task.py <ask id>            -> prints {"title", "desc", "assigned"} JSON
  python chat_task.py --auto              -> for every new ask in state/chat_asks.json
                                             that Claude judges to be a real request,
                                             create the Notion card, pop the crow's
                                             "Task made" bubble, and clear the ask

With the Claude CLI signed in, Claude reads the surrounding conversation
(thread, nearby messages, links, attachments) and writes the title and a
short brief. Without it, the title is cleaned up from the message and the
description quotes the conversation itself, so the context is never just
the one line. --auto needs Claude (it decides what's a real task); without
it the daily check-in makes those cards instead.
"""

import json
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATE = HERE / "state"
ASKS = STATE / "chat_asks.json"
CARDED = STATE / "chat_carded.json"
CLAUDE = Path.home() / ".local" / "bin" / "claude.exe"
MODEL = "claude-sonnet-5-5"

sys.path.insert(0, str(HERE))
import tasks as task_data  # noqa: E402


def _read(p, d):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return d


def _ask(aid):
    for it in _read(ASKS, {}).get("items", []):
        if it["id"] == aid:
            return it
    return None


def _clean_title(text):
    t = re.sub(r"@\S+(\s\S+)?", " ", text or "")          # @Name Surname
    t = re.sub(r"^[\s\-–—:,]+", "", re.sub(r"\s+", " ", t)).strip()
    t = re.split(r"(?<=[.?!])\s", t)[0]
    t = re.sub(r"^(hi|hey|hello)\b[\s,!]*", "", t, flags=re.I)
    t = re.sub(r"^[A-Z][a-z]+,\s+", "", t)                 # "Tian, website is..." -> "website is..."
    t = re.sub(r"^(i feel|i think)\s+(it'?s|it is)\s+(very\s+)?(urgent|important)\s+to\s+", "", t, flags=re.I)
    t = t.rstrip(".?! ")
    return (t[:1].upper() + t[1:])[:60] or "Request from Google Chat"


def _key_line(it):
    """The asker's most recent message that reads like a request."""
    who = it.get("from") or ""
    mine = []
    for ln in it.get("context", []):
        m = re.match(r"\[[^\]]*\]\s*([^:]+):\s*(.*)", ln)
        if m and m.group(1).strip() == who and m.group(2).strip():
            mine.append(re.sub(r"\s*\(attached:.*\)$", "", m.group(2)))
    for t in reversed(mine):
        if re.search(r"\?|\b(can|could|please|pls|need|urgent|not working|broken|fix)\b", t, re.I):
            return t
    return mine[-1] if mine else it.get("text")


def fallback(it):
    where = f" in {it['where']}" if it.get("where") else ""
    lines = [f"{it.get('from')} asked{where} on {(it.get('at') or '')[:10]}: {it.get('text')}", "",
             "Conversation:"] + it.get("context", [])[-10:]
    if it.get("links"):
        lines += ["", "Links:"] + it["links"]
    if it.get("files"):
        lines += ["", "Attached in chat: " + ", ".join(it["files"])]
    lines += ["", f"Chat: {it.get('link')}"]
    return {"title": _clean_title(_key_line(it)), "desc": "\n".join(lines),
            "assigned": it.get("from"), "is_task": True, "source": "fallback"}


PROMPT = """You turn a Google Chat request to the user into a task card. The user is
a designer. Read the whole conversation, not just the last line. Reply with
ONLY JSON:
{"is_task": true/false, "title": "<plain imperative, max 7 words, no @names>",
 "summary": "<1-2 sentences: what is being asked, by whom, and why/when>",
 "context": ["<3-6 short bullets of the useful background from the conversation:
   decisions, open questions, who said what, deadlines>"],
 "next": ["<2-4 concrete next steps for the user>"]}
is_task is false for thanks, FYIs, or things already answered by the user.
No em dashes. Never invent facts not in the conversation.

REQUEST FROM: {who}{where}, {when}
MESSAGE: {text}
CONVERSATION (oldest first, "You" = the user):
{ctx}
LINKS: {links}
ATTACHMENTS: {files}
"""


def with_claude(it):
    prompt = (PROMPT.replace("{who}", it.get("from") or "Someone")
              .replace("{where}", f" in {it['where']}" if it.get("where") else " (direct message)")
              .replace("{when}", (it.get("at") or "")[:10])
              .replace("{text}", it.get("text") or "")
              .replace("{ctx}", "\n".join(it.get("context", [])[-20:]))
              .replace("{links}", ", ".join(it.get("links", [])) or "none")
              .replace("{files}", ", ".join(it.get("files", [])) or "none"))
    r = subprocess.run([str(CLAUDE), "-p", "--model", MODEL, "--setting-sources", "project",
                        "--no-session-persistence", "--tools", "", "--output-format", "text"],
                       input=prompt, capture_output=True, text=True, encoding="utf-8", timeout=120,
                       cwd=str(HERE), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[:120])
    d = json.loads(re.search(r"\{.*\}", r.stdout, re.S).group(0))
    desc = [d.get("summary", ""), ""]
    if d.get("context"):
        desc += ["Context:"] + [f"- {c}" for c in d["context"]] + [""]
    if d.get("next"):
        desc += ["Next:"] + [f"- {n}" for n in d["next"]] + [""]
    if it.get("links"):
        desc += ["Links:"] + it["links"] + [""]
    desc += [f"Chat: {it.get('link')}"]
    return {"title": (d.get("title") or _clean_title(it.get("text")))[:70], "desc": "\n".join(desc).strip(),
            "short": d.get("summary", ""), "assigned": it.get("from"),
            "is_task": bool(d.get("is_task", True)), "source": "claude"}


def draft(it):
    try:
        return with_claude(it)
    except Exception:
        return fallback(it)


def _person_id(name):
    first = (name or "").split(" ")[0].lower()
    for p in task_data.config().get("people", []):
        if first and p["name"].lower().startswith(first):
            return p["id"]
    return None


def create_card(it, d):
    """Create the Notion card through the API (token in tasks_config.json)."""
    cfg = task_data.config()
    store = task_data.TaskStore()
    person = cfg.get("person_page_id")
    props = {
        "Task": {"title": [{"text": {"content": d["title"]}}]},
        "Status": {"select": {"name": "Not started"}},
        "Started Date": {"date": {"start": time.strftime("%Y-%m-%d")}},
        "Description": {"rich_text": [{"text": {"content": (d.get("short") or d["desc"])[:1900]}}]},
    }
    if person:
        props[cfg.get("person_property", "\U0001F465 D-Team")] = {"relation": [{"id": person}]}
    by = _person_id(d.get("assigned")) or person
    if by:
        props["Assigned By"] = {"relation": [{"id": by}]}
    blocks = [{"object": "block", "type": "paragraph",
               "paragraph": {"rich_text": [{"type": "text", "text": {"content": para[:1900]}}]}}
              for para in d["desc"].split("\n") if para.strip()]
    page = store._req("POST", "/pages", {"parent": {"database_id": cfg["database_id"]},
                                          "properties": props, "children": blocks[:90]})
    return page.get("url")


def auto():
    """New asks -> cards (Claude decides what's a real request)."""
    if not (task_data.has_token() and CLAUDE.exists()):
        return []
    carded = _read(CARDED, {})
    made = []
    for it in _read(ASKS, {}).get("items", []):
        if it["id"] in carded:
            continue
        try:
            d = with_claude(it)
        except Exception:
            return made          # Claude unavailable: leave it to the daily check-in
        if not d["is_task"]:
            carded[it["id"]] = None
            continue
        url = create_card(it, d)
        carded[it["id"]] = url
        task_data.notify_task_made(d["title"], d.get("short") or d["desc"][:300], [], url)
        made.append(d["title"])
        # it's a card now: drop it from "Asked of you"
        seen = _read(STATE / "chat_seen.json", [])
        seen.append(it["id"])
        task_data._write(STATE / "chat_seen.json", seen[-500:])
        asks = _read(ASKS, {})
        asks["items"] = [x for x in asks.get("items", []) if x["id"] != it["id"]]
        task_data._write(ASKS, asks)
    task_data._write(CARDED, carded)
    return made


if __name__ == "__main__":
    if "--auto" in sys.argv:
        print(json.dumps({"made": auto()}, ensure_ascii=False))
    else:
        it = _ask(sys.argv[1])
        print(json.dumps(draft(it) if it else {"error": "not found"}, ensure_ascii=False))

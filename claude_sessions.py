r"""Find the Claude desktop session (Code tab) that worked on a task.

The desktop app keeps one JSON per session (title, cliSessionId, activity)
under %LOCALAPPDATA%\Claude-Data\*\claude-code-sessions. A task is matched
to the session whose title shares the most meaningful words with the task
title (recent sessions win ties). claude://code/continue?session=local_...
opens it; with no good match, claude://code/new starts one about the task.
"""

import json
import os
import re
import time
import urllib.parse
from pathlib import Path

STOP = set("a an and the to of for in on with at by from is it be page new better more make add fix "
           "update design redesign ui ux task tasks do our my your".split())
_CACHE = {"at": 0, "items": []}


def _roots():
    base = Path(os.environ.get("LOCALAPPDATA", "")) / "Claude-Data"
    return list(base.glob("*/claude-code-sessions")) if base.exists() else []


def sessions(max_age=30):
    if time.time() - _CACHE["at"] < max_age:
        return _CACHE["items"]
    out = []
    for root in _roots():
        for f in root.glob("*/*/local_*.json"):
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except Exception:
                continue
            title = re.sub(r"^[^\w]+", "", d.get("title") or "").strip()
            if not title:
                continue
            out.append({"id": d.get("sessionId"), "title": title, "first": _first_prompt(d.get("cliSessionId")),
                        "archived": bool(d.get("isArchived")),
                        "at": d.get("lastActivityAt") or d.get("createdAt") or 0})
    _CACHE.update(at=time.time(), items=out)
    return out


PROJECTS = Path.home() / ".claude" / "projects"
_FIRST = {}


def _first_prompt(cli):
    """First thing typed in that session (from its transcript), cached."""
    if not cli:
        return ""
    if cli in _FIRST:
        return _FIRST[cli]
    txt = ""
    for f in PROJECTS.glob(f"*/{cli}.jsonl"):
        try:
            with open(f, encoding="utf-8") as fh:
                for i, ln in enumerate(fh):
                    if i > 60:
                        break
                    if '"type":"user"' not in ln.replace(" ", ""):
                        continue
                    m = json.loads(ln).get("message", {}).get("content")
                    if isinstance(m, list):
                        m = " ".join(x.get("text", "") for x in m if isinstance(x, dict))
                    if isinstance(m, str) and m.strip() and not m.lstrip().startswith("<"):
                        txt = m[:600]
                        break
        except Exception:
            pass
        break
    _FIRST[cli] = txt
    return txt


def _words(s):
    ws = re.findall(r"[a-z0-9$]+", (s or "").lower())
    return {w.rstrip("s") for w in ws if len(w) > 2 and w not in STOP}


def match(title, min_score=2.2):
    """Best session for a task title, or None. Rare shared words count more;
    the session title counts fully, its first prompt at half weight."""
    import math
    tw = _words(title)
    ss = [x for x in sessions() if "check-in" not in x["title"].lower()]
    if not tw or not ss:
        return None
    docs = [(_words(x["title"]), _words(x["first"])) for x in ss]
    n = len(ss)
    df = {}
    for a, b in docs:
        for w in a | b:
            df[w] = df.get(w, 0) + 1
    idf = {w: math.log((n + 1) / (df.get(w, 0) + 0.5)) for w in tw}
    scored = []
    for x, (a, b) in zip(ss, docs):
        in_title = tw & a
        shared = in_title | (tw & b)
        # needs at least one shared word in the chat's title and two overall,
        # so a single common word ("portal", "account") never decides it
        if not in_title or len(shared) < 2:
            continue
        score = sum(idf[w] for w in in_title) + 0.5 * sum(idf[w] for w in shared - in_title)
        if score >= min_score:
            scored.append((round(score, 1), x["at"], x))
    if not scored:
        return None
    scored.sort(key=lambda r: (r[0], r[1]), reverse=True)
    return scored[0][2]


def open_url(task):
    s = match(task.get("title"))
    if s:
        return "claude://code/continue?" + urllib.parse.urlencode(
            {"session": s["id"], "source": "desktop_action"}), s
    q = f"Let's work on my task \"{task.get('title')}\"."
    if task.get("desc"):
        q += "\n\n" + task["desc"][:1200]
    if task.get("url"):
        q += f"\n\nNotion card: {task['url']}"
    return "claude://code/new?" + urllib.parse.urlencode(
        {"q": q, "folder": str(Path.home() / ".claude"), "source": "desktop_action"}), None


if __name__ == "__main__":
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import tasks as task_data
    print(len(sessions()), "sessions")
    for t in task_data.TaskStore().snapshot()[0]:
        s = match(t["title"])
        print(f"{t['title'][:45]:45} -> {s['title'][:50] if s else '(new chat)'}")

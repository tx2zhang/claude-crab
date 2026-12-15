"""Task checklist data for the pet's Tasks panel.

Everything private (database id, your team page id, an optional Notion
integration token) lives in state/tasks_config.json, which is gitignored.

Files in state/:
  tasks_config.json  {"database_id", "person_page_id", "notion_url",
                      "token" (optional), "dev_status", "done_status"}
  tasks.json         cached open cards: {"fetched_at", "source", "tasks": [...]}
  tasks_queue.json   moves made in the panel that Notion hasn't seen yet

With a token, moves go straight to the Notion API and the list refreshes
itself. Without one, moves wait in the queue and the daily Claude check-in
(scheduled task) applies them and rewrites tasks.json.
"""

import json
import threading
import time
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

STATE_DIR = Path(__file__).resolve().parent / "state"
CONFIG_FILE = STATE_DIR / "tasks_config.json"
CACHE_FILE = STATE_DIR / "tasks.json"
QUEUE_FILE = STATE_DIR / "tasks_queue.json"
ORDER_FILE = STATE_DIR / "task_order.json"   # your drag order per section (local only)

API = "https://api.notion.com/v1"
NOTION_VERSION = "2022-06-28"

DEFAULT_DEV = "In  Development from Design"   # two spaces, as in Notion
DEFAULT_DONE = "Done"

# Column order for the panel. Anything else lands in "To do".
SECTION_ORDER = ("To do", "Designing", "Testing", "With dev")
# Status a card gets when dropped into a section ("With dev" uses dev_status).
SECTION_STATUS = {
    "To do": "Not started",
    "Designing": "In Design",
    "Testing": "Testing",
    "With dev": DEFAULT_DEV,
}

SECTION_OF = {
    "Not started": "To do",
    "In progress": "To do",
    "In Design": "Designing",
    "In  Development from Design": "With dev",
    "Testing": "Testing",
}


def _read(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write(path, data):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def config():
    return _read(CONFIG_FILE, {})


NOTICES_FILE = STATE_DIR / "task_notices.json"


def notify_task_made(title, desc="", images=(), url=None):
    """Ask the crow to pop a 'Task made' speech bubble.
    images: local image paths, shown as small squares."""
    items = _read(NOTICES_FILE, [])
    items.append({"title": title, "desc": desc or "", "images": list(images or []),
                  "url": url, "at": time.time()})
    _write(NOTICES_FILE, items[-20:])


def load_order():
    """{section: [task ids in the order you dragged them]}."""
    o = _read(ORDER_FILE, {})
    return o if isinstance(o, dict) else {}


def save_order(section, ids):
    o = load_order()
    o[section] = list(ids)
    _write(ORDER_FILE, o)


def apply_order(section, tasks):
    """Cards you placed keep your order; cards you never placed (new ones)
    go underneath, oldest first, so nothing new bumps your top picks."""
    order = {tid: i for i, tid in enumerate(load_order().get(section, []))}
    new = sorted((t for t in tasks if t["id"] not in order), key=lambda t: t.get("started") or "")
    placed = sorted((t for t in tasks if t["id"] in order), key=lambda t: order[t["id"]])
    return placed + new


def has_token():
    return bool(config().get("token"))


def section_of(status):
    return SECTION_OF.get(status, "To do")


class TaskStore:
    """Thread-safe view of the cached cards plus the pending-move queue."""

    def __init__(self):
        self.lock = threading.Lock()
        self.last_error = None
        self.syncing = False

    # ---------- reading ----------

    def snapshot(self):
        """(tasks, fetched_at, pending_count). Queued moves are applied on top
        of the cache so the panel shows what you did, not what Notion knows."""
        with self.lock:
            cache = _read(CACHE_FILE, {})
            queue = _read(QUEUE_FILE, [])
        tasks = {t["id"]: dict(t, orig_status=t.get("status")) for t in cache.get("tasks", [])}
        for q in queue:
            t = tasks.get(q["id"])
            if q.get("op") == "delete":
                tasks.pop(q["id"], None)
                continue
            if q.get("op") == "create":
                tasks[q["id"]] = {"id": q["id"], "title": q["title"], "status": q.get("status") or "Not started",
                                  "orig_status": q.get("status") or "Not started",
                                  "url": None, "started": date.today().isoformat(), "local": True}
            elif t is not None and q.get("to"):
                t["status"] = q["to"]
        today = date.today().isoformat()
        done = config().get("done_status", DEFAULT_DONE)
        # Cards moved to Done from the panel stay in the list (shown struck
        # through for undo); ones Notion already has as Done don't.
        live = [t for t in tasks.values()
                if t.get("status") != done or t.get("orig_status") != done]
        out = [t for t in live if not (t.get("snoozed_until") or "") > today]
        snoozed = [t for t in live if (t.get("snoozed_until") or "") > today]
        out.sort(key=lambda t: t.get("started") or "", reverse=True)
        snoozed.sort(key=lambda t: t.get("snoozed_until") or "")
        return out, cache.get("fetched_at"), queue, snoozed

    # ---------- writing ----------

    def move(self, task, to_status):
        """Record a move locally and push it in the background."""
        with self.lock:
            queue = _read(QUEUE_FILE, [])
            # A second move of the same card replaces the first (undo works).
            queue = [q for q in queue if not (q["id"] == task["id"] and q.get("op") != "create")]
            if task.get("local"):
                # Card not in Notion yet: just change the queued create.
                for q in queue:
                    if q["id"] == task["id"]:
                        q["status"] = to_status
            elif to_status != task.get("orig_status", task.get("status")):
                queue.append({"op": "move", "id": task["id"], "url": task.get("url"),
                              "title": task.get("title"), "to": to_status,
                              "at": time.time()})
            _write(QUEUE_FILE, queue)
        self.push_async()

    def delete(self, task):
        """Delete a card: Notion moves it to Trash (restorable there for 30 days).
        A card not in Notion yet is just dropped."""
        if task.get("local"):
            self.unqueue(task["id"])
            return
        with self.lock:
            queue = [q for q in _read(QUEUE_FILE, []) if q["id"] != task["id"]]
            queue.append({"op": "delete", "id": task["id"], "url": task.get("url"),
                          "title": task.get("title"), "at": time.time()})
            _write(QUEUE_FILE, queue)
        self.push_async()

    def unqueue(self, task_id):
        """Undo a change that hasn't reached Notion yet."""
        with self.lock:
            full = _read(QUEUE_FILE, [])
            queue = [q for q in full if q["id"] != task_id]
            _write(QUEUE_FILE, queue)
        for q in full:
            if q["id"] == task_id:
                for img in q.get("images", []):
                    try:
                        Path(img).unlink()
                    except Exception:
                        pass

    def snooze(self, task, until):
        """Snooze (until = 'YYYY-MM-DD') or wake (until = None) a card.
        Local only: it hides the card here and tells the daily check-in to
        leave it alone; Notion has no snooze field."""
        with self.lock:
            cache = _read(CACHE_FILE, {})
            for t in cache.get("tasks", []):
                if t["id"] == task["id"]:
                    t["snoozed_until"] = until
            _write(CACHE_FILE, cache)
            path = config().get("checkin_state")
            if path and task.get("url"):
                p = Path(path)
                st = _read(p, {"cards": {}})
                key = "https://app.notion.com/p/" + task["id"]
                card = st.setdefault("cards", {}).setdefault(key, {})
                card["snoozed_until"] = until
                card.setdefault("note", task.get("title", ""))
                if until is None:
                    card["note"] = (card.get("note") or "") + " (woken in pet)"
                _write(p, st)

    def add(self, title, assigned_by=None, assigned_name=None, description="", images=(),
            local_id=None):
        """Queue a new card. assigned_by is a team page id (default: you),
        images are local file paths under state/task_images."""
        title = title.strip()
        if not title:
            return
        entry = {"op": "create", "id": local_id or f"local-{int(time.time() * 1000)}",
                 "title": title, "status": "Not started", "at": time.time()}
        if assigned_by:
            entry["assigned_by"] = assigned_by
            entry["assigned_by_name"] = assigned_name or ""
        if description.strip():
            entry["description"] = description.strip()
        if images:
            entry["images"] = list(images)
        with self.lock:
            queue = _read(QUEUE_FILE, [])
            queue.append(entry)
            _write(QUEUE_FILE, queue)
        self.push_async()

    # ---------- Notion API (only with a token) ----------

    def _req(self, method, path, body=None):
        cfg = config()
        req = urllib.request.Request(
            API + path, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": f"Bearer {cfg['token']}",
                     "Notion-Version": NOTION_VERSION,
                     "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode())

    def push_async(self, then=None):
        if self.syncing:
            self._again = True     # run once more when the current sync ends
        if not has_token() or self.syncing:
            if then:
                then()
            return

        def run():
            self.sync()
            if then:
                then()
        threading.Thread(target=run, daemon=True).start()

    def sync(self):
        """Push queued moves, then pull a fresh list. Token required."""
        if not has_token():
            return False
        self.syncing = True
        try:
            cfg = config()
            today = date.today().isoformat()
            person = cfg.get("person_page_id")
            with self.lock:
                queue = _read(QUEUE_FILE, [])
            left = []
            for q in queue:
                try:
                    if q["op"] == "create":
                        if q.get("images"):
                            # The API path can't upload files; cards with
                            # images wait for the daily check-in, which can.
                            left.append(q)
                            continue
                        props = {
                            "Task": {"title": [{"text": {"content": q["title"]}}]},
                            "Status": {"select": {"name": q.get("status", "Not started")}},
                            "Started Date": {"date": {"start": today}},
                        }
                        if person:
                            props[cfg.get("person_property", "👥 D-Team")] = {"relation": [{"id": person}]}
                        if q.get("assigned_by") or person:
                            props["Assigned By"] = {"relation": [{"id": q.get("assigned_by") or person}]}
                        if q.get("description"):
                            props["Description"] = {"rich_text": [
                                {"text": {"content": q["description"][:1900]}}]}
                        self._req("POST", "/pages", {
                            "parent": {"database_id": cfg["database_id"]},
                            "properties": props})
                    elif q["op"] == "delete":
                        self._req("PATCH", f"/pages/{q['id']}", {"archived": True})
                    else:
                        props = {"Status": {"select": {"name": q["to"]}},
                                 "Last Date Changed": {"date": {"start": today}}}
                        if q["to"] == cfg.get("done_status", DEFAULT_DONE):
                            props["End Date"] = {"date": {"start": today}}
                        self._req("PATCH", f"/pages/{q['id']}", {"properties": props})
                except Exception as e:
                    self.last_error = str(e)
                    left.append(q)
            with self.lock:
                # Keep anything added while we were pushing.
                current = _read(QUEUE_FILE, [])
                sent = [q for q in queue if q not in left]
                current = [q for q in current if q not in sent]
                _write(QUEUE_FILE, current)
            self.pull()
            if not left:
                self.last_error = None
            return not left
        except Exception as e:
            self.last_error = str(e)
            return False
        finally:
            self.syncing = False
            if getattr(self, "_again", False):
                self._again = False
                threading.Thread(target=self.sync, daemon=True).start()

    def pull(self):
        cfg = config()
        flt = [{"property": "Status", "select": {"does_not_equal": cfg.get("done_status", DEFAULT_DONE)}}]
        if cfg.get("person_page_id"):
            flt.insert(0, {"property": cfg.get("person_property", "👥 D-Team"),
                           "relation": {"contains": cfg["person_page_id"]}})
        body = {"filter": {"and": flt},
                "sorts": [{"property": "Started Date", "direction": "descending"}], "page_size": 100}
        res = self._req("POST", f"/databases/{cfg['database_id']}/query", body)
        old = {t["id"]: t for t in _read(CACHE_FILE, {}).get("tasks", [])}
        tasks = []
        for p in res.get("results", []):
            pr = p["properties"]
            title = "".join(x.get("plain_text", "") for x in pr.get("Task", {}).get("title", []))
            status = (pr.get("Status", {}).get("select") or {}).get("name", "")
            started = ((pr.get("Started Date", {}).get("date") or {}).get("start") or "")[:10]
            pid = p["id"].replace("-", "")
            desc = "".join(x.get("plain_text", "")
                           for x in pr.get("Description", {}).get("rich_text", []))[:200]
            tasks.append({"id": pid, "title": title, "status": status,
                          "url": p.get("url"), "started": started, "desc": desc,
                          "snoozed_until": old.get(pid, {}).get("snoozed_until")})
        with self.lock:
            _write(CACHE_FILE, {"fetched_at": time.time(), "source": "notion-api",
                                "tasks": tasks})

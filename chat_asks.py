"""What people asked of you in Google Chat, for the crow's "Asked of you" list.

  python chat_asks.py --login   -> one-time Google sign-in (opens the browser)
  python chat_asks.py           -> writes state/chat_asks.json

Read-only. Uses the Google Chat API with your own login (OAuth, desktop
client). Never sends, reacts or marks anything as read.

An "ask" is:
  * a direct message from someone else that you haven't answered since, or
  * a message in a space that @mentions you, with no reply from you after it
    in that thread,
from the last few days. Questions and requests come first.

Setup files (all in state/, which is gitignored):
  google_client.json  the OAuth desktop client you download from Google Cloud
  google_token.json   your refresh token, written by --login
  chat_asks.json      the output the crow reads
  chat_seen.json      asks you dismissed in the crow
"""

import base64
import hashlib
import http.server
import json
import os
import re
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATE = HERE / "state"
CLIENT = STATE / "google_client.json"
TOKEN = STATE / "google_token.json"
OUT = STATE / "chat_asks.json"
SEEN = STATE / "chat_seen.json"

SCOPES = [
    "openid", "email",
    "https://www.googleapis.com/auth/chat.spaces.readonly",
    "https://www.googleapis.com/auth/chat.messages.readonly",
    "https://www.googleapis.com/auth/directory.readonly",   # names of who asked
]
CHAT = "https://chat.googleapis.com/v1"
DAYS = 4
ASK_WORDS = re.compile(
    r"\?|\b(can|could|would|will) (you|u)\b|\bplease\b|\bpls\b|\bplz\b|\bneed (you|u)\b|"
    r"\bcan we\b|\blet me know\b|\blmk\b|\bwhen (can|will)\b|\basap\b|\burgent\b|\bfix\b|"
    r"\bupdate\b|\bcheck\b|\breview\b|\bsend\b|\bmake\b|\badd\b|\bchange\b", re.I)


def _read(p, default):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return default


def _write(p, data):
    STATE.mkdir(parents=True, exist_ok=True)
    tmp = Path(p).with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)


def _client():
    c = _read(CLIENT, None)
    if not c:
        raise SystemExit(f"Missing {CLIENT}. Download the OAuth desktop client JSON there.")
    return c.get("installed") or c.get("web") or c


def _post_form(url, data):
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode(),
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def _id_token_sub(id_token):
    try:
        payload = id_token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        d = json.loads(base64.urlsafe_b64decode(payload))
        return d.get("sub"), d.get("email")
    except Exception:
        return None, None


# ---------- one-time login (loopback + PKCE) ----------

def login():
    c = _client()
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = secrets.token_urlsafe(16)
    got = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if q.get("state", [""])[0] == state:
                got["code"] = q.get("code", [None])[0]
                got["error"] = q.get("error", [None])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            msg = "Signed in. You can close this tab." if got.get("code") else "Sign-in didn't finish."
            self.wfile.write(f"<p style='font:16px sans-serif;margin:40px'>{msg}</p>".encode())

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    redirect = f"http://127.0.0.1:{srv.server_port}"
    url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({
        "client_id": c["client_id"], "redirect_uri": redirect, "response_type": "code",
        "scope": " ".join(SCOPES), "access_type": "offline", "prompt": "consent",
        "code_challenge": challenge, "code_challenge_method": "S256", "state": state})
    print("Opening the Google sign-in page in your browser...")
    webbrowser.open(url)
    deadline = time.time() + 900
    srv.timeout = 5
    while time.time() < deadline and not got.get("code") and not got.get("error"):
        srv.handle_request()
    srv.server_close()
    if not got.get("code"):
        raise SystemExit(f"Sign-in failed: {got.get('error') or 'timed out'}")
    tok = _post_form("https://oauth2.googleapis.com/token", {
        "client_id": c["client_id"], "client_secret": c.get("client_secret", ""),
        "code": got["code"], "code_verifier": verifier, "grant_type": "authorization_code",
        "redirect_uri": redirect})
    sub, email = _id_token_sub(tok.get("id_token", ""))
    _write(TOKEN, {"refresh_token": tok["refresh_token"], "access_token": tok["access_token"],
                   "expires_at": time.time() + tok.get("expires_in", 3600) - 60,
                   "user_id": sub, "email": email})
    print("Signed in.")


def access_token():
    t = _read(TOKEN, None)
    if not t:
        raise RuntimeError("not signed in")
    if t.get("expires_at", 0) > time.time():
        return t["access_token"], t
    c = _client()
    tok = _post_form("https://oauth2.googleapis.com/token", {
        "client_id": c["client_id"], "client_secret": c.get("client_secret", ""),
        "refresh_token": t["refresh_token"], "grant_type": "refresh_token"})
    t["access_token"] = tok["access_token"]
    t["expires_at"] = time.time() + tok.get("expires_in", 3600) - 60
    _write(TOKEN, t)
    return t["access_token"], t


def get(url, params=None):
    tok, _ = access_token()
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {tok}"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def paged(url, key, params=None, limit=500):
    out, params = [], dict(params or {})
    while True:
        d = get(url, params)
        out += d.get(key, [])
        nxt = d.get("nextPageToken")
        if not nxt or len(out) >= limit:
            return out
        params["pageToken"] = nxt


# ---------- names ----------

_NAMES = {}


def names_for(user_ids):
    """users/123 -> display name, via the People API directory."""
    need = [u for u in set(user_ids) if u and u not in _NAMES]
    for i in range(0, len(need), 50):
        chunk = need[i:i + 50]
        try:
            d = get("https://people.googleapis.com/v1/people:batchGet",
                    [("resourceNames", "people/" + u.split("/")[-1]) for u in chunk]
                    + [("personFields", "names")])
        except Exception:
            d = {}
        for r in d.get("responses", []):
            rn = (r.get("requestedResourceName") or "").replace("people/", "users/")
            nm = ((r.get("person") or {}).get("names") or [{}])[0].get("displayName")
            if rn and nm:
                _NAMES[rn] = nm
    return {u: _NAMES.get(u) for u in user_ids}


# ---------- asks ----------

def _link(space, thread=None, dm=False):
    sid = space.split("/")[-1]
    if dm:
        return f"https://chat.google.com/dm/{sid}"
    if thread:
        return f"https://chat.google.com/room/{sid}/{thread.split('/')[-1]}"
    return f"https://chat.google.com/room/{sid}"


def collect():
    _, tok = access_token()
    me = f"users/{tok.get('user_id')}"
    since = (datetime.now(timezone.utc) - timedelta(days=DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    spaces = paged(f"{CHAT}/spaces", "spaces", {"pageSize": 100})
    asks = []
    for sp in spaces:
        if sp.get("lastActiveTime") and sp["lastActiveTime"] < since:
            continue
        dm = sp.get("spaceType") == "DIRECT_MESSAGE"
        try:
            msgs = paged(f"{CHAT}/{sp['name']}/messages", "messages",
                         {"pageSize": 100, "filter": f'createTime > "{since}"'}, limit=300)
        except urllib.error.HTTPError:
            continue
        msgs.sort(key=lambda m: m.get("createTime", ""))
        if dm:
            # Unanswered: everything from them after my last message.
            last_mine = max((m["createTime"] for m in msgs if (m.get("sender") or {}).get("name") == me),
                            default="")
            theirs = [m for m in msgs if (m.get("sender") or {}).get("name") not in (me, None)
                      and m["createTime"] > last_mine and (m.get("text") or "").strip()]
            if theirs:
                asks.append({"kind": "dm", "space": sp["name"], "msgs": theirs[-4:],
                             "link": _link(sp["name"], dm=True), "where": None,
                             "context": msgs[-14:]})
        else:
            for m in msgs:
                mentioned = any(((a.get("userMention") or {}).get("user") or {}).get("name") == me
                                for a in m.get("annotations") or [])
                if not mentioned or (m.get("sender") or {}).get("name") == me:
                    continue
                th = (m.get("thread") or {}).get("name")
                replied = any((x.get("sender") or {}).get("name") == me and x["createTime"] > m["createTime"]
                              and (x.get("thread") or {}).get("name") == th for x in msgs)
                if not replied:
                    # context: the whole thread, plus what was said around it in the space
                    i = msgs.index(m)
                    around = msgs[max(0, i - 8): i + 10]
                    thread = [x for x in msgs if (x.get("thread") or {}).get("name") == th]
                    ctx = sorted({x["name"]: x for x in around + thread}.values(),
                                 key=lambda x: x.get("createTime", ""))
                    asks.append({"kind": "mention", "space": sp["name"], "msgs": [m],
                                 "link": _link(sp["name"], th), "where": sp.get("displayName"),
                                 "context": ctx})
    senders = [(a["msgs"][-1].get("sender") or {}).get("name") for a in asks]
    names = names_for(senders + [(x.get("sender") or {}).get("name")
                                 for a in asks for x in a.get("context", [])])
    my_name = None
    seen = set(_read(SEEN, []))
    items = []
    for a, who in zip(asks, senders):
        last = a["msgs"][-1]
        text = " ".join((m.get("text") or "").strip() for m in a["msgs"])
        text = text.replace(f"<{me}>", "@you")
        text = re.sub(r"\s+", " ", re.sub(r"<users/\d+>", "@someone", text)).strip()
        aid = last.get("name")
        if not text or aid in seen:
            continue
        ctx_lines, links, files = [], [], []
        for x in a.get("context", []):
            sx = (x.get("sender") or {}).get("name")
            nm = "You" if sx == me else (names.get(sx) or "Someone")
            t = (x.get("text") or "").replace(f"<{me}>", "@you")
            t = re.sub(r"\s+", " ", re.sub(r"<users/\d+>", "@someone", t)).strip()
            att = [at.get("contentName") for at in x.get("attachment") or [] if at.get("contentName")]
            files += att
            links += re.findall(r"https?://\S+", t)
            if t or att:
                ctx_lines.append(f"[{(x.get('createTime') or '')[:16].replace('T', ' ')}] {nm}: {t[:500]}"
                                 + (f" (attached: {', '.join(att)})" if att else ""))
        items.append({"id": aid, "kind": a["kind"], "from": names.get(who) or "Someone",
                      "where": a["where"], "text": text[:400], "at": last.get("createTime"),
                      "link": a["link"], "ask": bool(ASK_WORDS.search(text)),
                      "context": ctx_lines[-20:], "links": list(dict.fromkeys(links))[:10],
                      "files": list(dict.fromkeys(files))[:10]})
    items = sorted(items, key=lambda x: x["at"] or "", reverse=True)
    items = [i for i in items if i["ask"]]   # "thanks!" and the like aren't asks
    return items[:12]


def main():
    if "--login" in sys.argv:
        login()
        return
    try:
        items = collect()
        _write(OUT, {"fetched_at": time.time(), "items": items})
        print(json.dumps({"count": len(items),
                          "from": [i["from"] for i in items]}, ensure_ascii=False))
    except Exception as e:
        prev = _read(OUT, {"items": []})
        msg = str(e)
        if isinstance(e, urllib.error.HTTPError):
            try:
                msg = f"{e.code}: " + json.loads(e.read().decode())["error"]["message"]
            except Exception:
                msg = f"HTTP {e.code}"
        prev.update({"error": msg[:160], "error_at": time.time()})
        _write(OUT, prev)
        print("error:", msg)
        sys.exit(1)


if __name__ == "__main__":
    main()

"""Settings window: turn the crow's optional integrations on and off.

Out of the box (e.g. a fresh GitHub install) everything here is OFF, and the
crow is just the Claude status pet + usage panel. Turning a switch on asks
for what it needs:

  Notion tasks      your Notion integration token + the task database link.
                    Adds the Tasks panel (and Do today) above the usage panel.
  Google Chat asks  an OAuth desktop-client file from Google Cloud, then a
                    one-time Google sign-in in the browser. Adds "Asked of
                    you" to the Tasks panel. Read-only.

State: settings.json "integrations": {"notion": bool, "gchat": bool}.
Secrets stay in state/ (gitignored): tasks_config.json, google_client.json,
google_token.json.
"""

import json
import re
import shutil
import subprocess
import sys
import threading
import tkinter as tk
import tkinter.font as tkfont
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATE = HERE / "state"
CONFIG = STATE / "tasks_config.json"
G_CLIENT = STATE / "google_client.json"
G_TOKEN = STATE / "google_token.json"

BG, FIELD, TEXT, DIM, ACCENT, ON = "#120d24", "#1e1638", "#f3f0ff", "#aaa3d2", "#8b5cf6", "#6ee7a8"


def enabled(settings, name):
    return bool((settings.get("integrations") or {}).get(name))


def _cfg():
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except Exception:
        return {}


def notion_ready():
    c = _cfg()
    return bool(c.get("token") and c.get("database_id"))


def gchat_ready():
    return G_CLIENT.exists() and G_TOKEN.exists()


class SettingsWindow:
    W = 340

    def __init__(self, host):
        self.host = host
        m = sys.modules["__main__"]
        self.dp = dp = m.dp
        existing = getattr(host, "_settings_win", None)
        if existing is not None:
            try:
                existing.win.lift()
                existing.win.focus_force()
                return
            except Exception:
                pass
        host._settings_win = self
        self.f_title = tkfont.Font(family="Segoe UI Semibold", size=11)
        self.f_body = tkfont.Font(family="Segoe UI", size=9)
        self.f_small = tkfont.Font(family="Segoe UI", size=8)
        self.f_btn = tkfont.Font(family="Segoe UI Semibold", size=8)

        win = self.win = tk.Toplevel(host.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg=BG)
        self.body = tk.Frame(win, bg=BG)
        self.body.pack(fill="both", expand=True, padx=dp(16), pady=(dp(14), dp(16)))
        head = tk.Frame(self.body, bg=BG)
        head.pack(fill="x")
        tk.Label(head, text="Settings", bg=BG, fg=TEXT, font=self.f_title).pack(side="left")
        x = tk.Label(head, text="✕", bg=BG, fg=DIM, font=self.f_body, cursor="hand2")
        x.pack(side="right")
        x.bind("<Button-1>", lambda e: self.close())
        win.bind("<Escape>", lambda e: self.close())
        # drag the window by its header
        head.bind("<Button-1>", self._grab)
        head.bind("<B1-Motion>", self._move)

        self.rows = tk.Frame(self.body, bg=BG)
        self.rows.pack(fill="x", pady=(dp(10), 0))
        self.render()
        self._place()
        self._round()
        win.after(30, win.focus_force)

    # ---------- window bits ----------

    def _grab(self, e):
        self._gx, self._gy = e.x_root - self.win.winfo_x(), e.y_root - self.win.winfo_y()

    def _move(self, e):
        self.win.geometry(f"+{e.x_root - self._gx}+{e.y_root - self._gy}")

    def _place(self):
        h = self.host
        self.win.update_idletasks()
        w, ht = self.dp(self.W), self.win.winfo_reqheight()
        cx = h.root.winfo_x() + h.crab_label.winfo_x() + h.crab_label.winfo_width() // 2
        cy = h.root.winfo_y() + h.crab_label.winfo_y()
        x, y = cx - w // 2, cy - ht - self.dp(16)
        try:
            area = sys.modules["__main__"].monitor_work_area(cx, cy)
            if area:
                l, t, r, b = area
                x = max(l + 8, min(x, r - w - 8))
                y = max(t + 8, min(y, b - ht - 8))
        except Exception:
            pass
        self.win.geometry(f"{w}x{ht}+{x}+{y}")

    def _round(self):
        try:
            import ctypes
            self.win.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.win.winfo_id()) or self.win.winfo_id()
            pref = ctypes.c_int(2)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), 4)
            col = ctypes.c_uint(0x8b | (0x5c << 8) | (0xf6 << 16))
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(col), 4)
        except Exception:
            pass

    def close(self):
        self.host._settings_win = None
        try:
            self.win.destroy()
        except Exception:
            pass

    def _btn(self, parent, text, cmd, primary=False):
        b = tk.Label(parent, text=text, bg=ACCENT if primary else "#2f2654", fg=TEXT,
                     font=self.f_btn, padx=self.dp(10), pady=self.dp(4), cursor="hand2")
        b.bind("<Button-1>", lambda e: cmd())
        return b

    def _switch(self, parent, on, cmd):
        dp = self.dp
        w, h = dp(34), dp(18)
        c = tk.Canvas(parent, width=w, height=h, bg=BG, highlightthickness=0, cursor="hand2")
        r = h / 2
        fill = ON if on else "#3a3158"
        c.create_oval(0, 0, h, h, fill=fill, outline="")
        c.create_oval(w - h, 0, w, h, fill=fill, outline="")
        c.create_rectangle(r, 0, w - r, h, fill=fill, outline="")
        k = dp(3)
        kx = w - h + k if on else k
        c.create_oval(kx, k, kx + h - 2 * k, h - k, fill="#ffffff", outline="")
        c.bind("<Button-1>", lambda e: cmd())
        return c

    # ---------- content ----------

    def _set(self, name, value):
        s = self.host.settings
        s.setdefault("integrations", {})[name] = value
        sys.modules["__main__"].save_settings(s)
        tp = getattr(self.host, "_tasks_panel", None)
        if tp is not None and tp.visible:
            tp.render()

    def render(self, msg=None):
        for w in self.rows.winfo_children():
            w.destroy()
        s = self.host.settings
        self._row("Notion tasks", enabled(s, "notion"), notion_ready(), "notion")
        self._row("Google Chat asks", enabled(s, "gchat"), gchat_ready(), "gchat")
        if msg:
            tk.Label(self.rows, text=msg, bg=BG, fg=DIM, font=self.f_small, wraplength=self.dp(300),
                     justify="left").pack(fill="x", pady=(self.dp(8), 0))
        try:
            self._place()
        except Exception:
            pass

    def _row(self, label, on, ready, name):
        dp = self.dp
        row = tk.Frame(self.rows, bg=BG)
        row.pack(fill="x", pady=dp(6))
        tk.Label(row, text=label, bg=BG, fg=TEXT, font=self.f_body).pack(side="left")
        state = "Connected" if (on and ready) else ("Not connected" if on else "")
        if state:
            tk.Label(row, text=state, bg=BG, fg=ON if ready else "#ffc37a",
                     font=self.f_small).pack(side="left", padx=dp(8))
        self._switch(row, on, lambda: self._toggle(name, on, ready)).pack(side="right")
        if on and not ready:
            self._connect_form(name)

    def _toggle(self, name, on, ready):
        self._set(name, not on)
        self.render()

    # ---------- connect flows ----------

    def _connect_form(self, name):
        dp = self.dp
        box = tk.Frame(self.rows, bg=FIELD)
        box.pack(fill="x", pady=(0, dp(6)))
        inner = tk.Frame(box, bg=FIELD)
        inner.pack(fill="x", padx=dp(12), pady=dp(10))
        if name == "notion":
            self._notion_form(inner)
        else:
            self._gchat_form(inner)

    def _entry(self, parent, show=None):
        e = tk.Entry(parent, font=self.f_body, bg=BG, fg=TEXT, insertbackground=TEXT,
                     relief="flat", highlightthickness=1, highlightbackground="#3a3158",
                     highlightcolor=ACCENT, show=show or "")
        e.pack(fill="x", ipady=self.dp(3), pady=(self.dp(2), self.dp(8)))
        e.bind("<Button-1>", lambda ev: (self.win.focus_force(), e.focus_set()), add="+")
        return e

    def _notion_form(self, f):
        dp = self.dp
        tk.Label(f, text="Integration token", bg=FIELD, fg=DIM, font=self.f_small).pack(anchor="w")
        tok = self._entry(f, show="•")
        tk.Label(f, text="Task database link", bg=FIELD, fg=DIM, font=self.f_small).pack(anchor="w")
        url = self._entry(f)
        hint = tk.Label(f, text="Token: notion.so/my-integrations. Then share the database with it "
                        "(••• › Connections).", bg=FIELD, fg=DIM, font=self.f_small,
                        wraplength=dp(280), justify="left")
        hint.pack(anchor="w", pady=(0, dp(8)))
        status = tk.Label(f, text="", bg=FIELD, fg="#ffc37a", font=self.f_small, wraplength=dp(280),
                          justify="left")

        def connect():
            t, u = tok.get().strip(), url.get().strip()
            m = re.search(r"([0-9a-f]{32})", u.replace("-", ""))
            if not t or not m:
                status.configure(text="Paste the token and the database link.")
                status.pack(anchor="w")
                return
            db = m.group(1)
            status.configure(text="Checking…", fg=DIM)
            status.pack(anchor="w")

            def run():
                try:
                    req = urllib.request.Request(f"https://api.notion.com/v1/databases/{db}",
                                                 headers={"Authorization": f"Bearer {t}",
                                                          "Notion-Version": "2022-06-28"})
                    with urllib.request.urlopen(req, timeout=20) as r:
                        json.loads(r.read().decode())
                    cfg = _cfg()
                    cfg.update({"token": t, "database_id": db, "notion_url": u})
                    STATE.mkdir(parents=True, exist_ok=True)
                    CONFIG.write_text(json.dumps(cfg, indent=1, ensure_ascii=False), encoding="utf-8")
                    self.host.root.after(0, lambda: self.render("Notion connected."))
                except Exception as e:
                    code = getattr(e, "code", None)
                    why = ("Token not accepted." if code == 401 else
                           "Can't see that database. Share it with the integration." if code == 404
                           else "Couldn't reach Notion.")
                    self.host.root.after(0, lambda: status.configure(text=why, fg="#ffc37a"))
            threading.Thread(target=run, daemon=True).start()
        self._btn(f, "Connect", connect, primary=True).pack(anchor="w")

    def _gchat_form(self, f):
        dp = self.dp
        have_client = G_CLIENT.exists()
        tk.Label(f, text=("1. Google Cloud: enable Chat + People APIs, make a Desktop OAuth "
                          "client, download its JSON."), bg=FIELD, fg=DIM, font=self.f_small,
                 wraplength=dp(280), justify="left").pack(anchor="w")
        row = tk.Frame(f, bg=FIELD)
        row.pack(fill="x", pady=(dp(6), dp(8)))
        self._btn(row, "Choose file…", self._pick_client).pack(side="left")
        if have_client:
            tk.Label(row, text="Added", bg=FIELD, fg=ON, font=self.f_small).pack(side="left", padx=dp(8))
        tk.Label(f, text="2. Sign in with Google (opens your browser).", bg=FIELD, fg=DIM,
                 font=self.f_small).pack(anchor="w")
        self.g_status = tk.Label(f, text="", bg=FIELD, fg=DIM, font=self.f_small)
        b = self._btn(f, "Sign in", self._google_login, primary=have_client)
        b.pack(anchor="w", pady=(dp(6), 0))
        self.g_status.pack(anchor="w", pady=(dp(4), 0))

    def _pick_client(self):
        from tkinter import filedialog
        self.win.attributes("-topmost", False)
        try:
            p = filedialog.askopenfilename(parent=self.win, title="Google OAuth client file",
                                           filetypes=[("JSON", "*.json")])
        finally:
            self.win.attributes("-topmost", True)
        if p:
            try:
                d = json.loads(Path(p).read_text(encoding="utf-8"))
                if not (d.get("installed") or d.get("web")):
                    raise ValueError
                STATE.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(p, G_CLIENT)
                self.render("Client file added. Now sign in.")
            except Exception:
                self.render("That isn't an OAuth client file.")

    def _google_login(self):
        if not G_CLIENT.exists():
            self.g_status.configure(text="Add the client file first.", fg="#ffc37a")
            return
        self.g_status.configure(text="Finish the sign-in in your browser…", fg=DIM)
        py = sys.executable.replace("pythonw.exe", "python.exe")

        def run():
            r = subprocess.run([py, str(HERE / "chat_asks.py"), "--login"], capture_output=True,
                               text=True, timeout=960,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if r.returncode == 0:
                subprocess.run([py, str(HERE / "chat_asks.py")], capture_output=True, timeout=120,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                self.host.root.after(0, lambda: self.render("Google Chat connected."))
            else:
                self.host.root.after(0, lambda: self.render("Sign-in didn't finish. Try again."))
        threading.Thread(target=run, daemon=True).start()

"""Tasks checklist panel, stacked above the usage panel.

Look: Frutiger Aero glass (glossy, watery, bubbly) on a Halloween night,
with a pool of glowing potion at the bottom, to match the crow's cauldron.
Art lives in potion_art.py; this file is layout + behaviour.

Check a card and it moves to Done. Uncheck to undo. Drag a card into
another section to change its column, or onto the Done pool. Click the
crow in the title to switch colour theme. Nothing here opens the browser
except the Notion button.
"""

import re
import time
from pathlib import Path
import tkinter as tk
import tkinter.font as tkfont
import webbrowser
from datetime import date, datetime, timedelta

import numpy as np
from PIL import Image, ImageTk

import potion_art as art
import tasks as task_data

THEME_ORDER = ("potion", "pumpkin", "moonlit")
CHIP_INK = "#1b1030"


def _hex(c):
    return "#%02x%02x%02x" % tuple(c[:3])


def _ago(ts):
    if not ts:
        return "never"
    s = time.time() - ts
    if s < 90:
        return "just now"
    if s < 3600:
        return f"{int(s // 60)}m ago"
    if s < 86400:
        return f"{int(s // 3600)}h ago"
    return f"{int(s // 86400)}d ago"


def _short_date(iso):
    try:
        return datetime.strptime(iso[:10], "%Y-%m-%d").strftime("%b %d").replace(" 0", " ")
    except Exception:
        return ""


def _fade_line(w, h, color):
    a = np.linspace(150, 0, max(1, w))[None, :].repeat(h, 0)
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    arr[..., :3] = color
    arr[..., 3] = a.astype(np.uint8)
    return Image.fromarray(arr, "RGBA")


class TasksPanel:
    COL = 272      # design px, one column of cards
    GAP = 14       # between the two columns
    W = 10 + 4 + COL + GAP + COL + 4 + 10   # whole panel
    LEFT = ("To do",)                       # under Do today + Asked of you
    RIGHT = ("Designing", "Testing", "With dev", "Snoozed")

    def __init__(self, host, dp, scale, transparent_key, on_close):
        self.host = host
        self.dp = dp
        self.scale = scale
        self.key = transparent_key
        self.on_close = on_close
        self.store = task_data.TaskStore()
        self.visible = False
        self.h = dp(200)
        self._cache = {}
        self._checked = {}       # task id -> {"prev": status, "to": status} this session
        self._rows = {}          # row tag -> task, for click + drag hit-testing
        self._row_y = {}         # row tag -> top y, so a drag lifts the card from its spot
        self._row_x = {}         # row tag -> left x (the bubble sits at the start)
        self._last_done = None   # {"t", "at"}: the card you just completed, for Undo
        self._view_id = None     # card shown in the view popup
        self._drag = None
        self._sec_bounds = []    # [(section, y_top, y_bottom)]
        self._sec_rows = {}      # section -> [(task, row y)] as drawn
        self._done_zone = None   # (y_top, y_bottom) of the Done drop pool
        self._list_x = (0, 0)
        self._cols = [(0, 0), (0, 0)]   # x ranges of the two columns
        self._sec_col = {}               # section -> column index
        self._entry = None
        self._click = {}
        self._open_snoozed = False
        self._open_waiting = False
        self._form = None
        self._sg_open = None     # which suggestion is opened to show its steps
        self._sg_fold = False
        self._sg_busy = False
        self._ask_open = None    # id of the opened Google Chat ask
        self._ask_box = None     # its bounds, for closing on mouse-out
        self._ask_hover_after = None
        self._ask_watching = False
        self._ask_rows = {}
        self._ask_busy = False

        win = self.win = tk.Toplevel(host.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        try:
            win.attributes("-transparentcolor", transparent_key)
            win.attributes("-alpha", 1.0)
        except tk.TclError:
            pass
        win.configure(bg=transparent_key)
        self.canvas = tk.Canvas(win, width=dp(self.W), height=self.h, bg=transparent_key,
                                highlightthickness=0, bd=0)
        self.canvas.pack()
        self.f_title = tkfont.Font(family="Segoe UI Semibold", size=11)
        self.f_body = tkfont.Font(family="Segoe UI", size=9)
        self.f_strike = tkfont.Font(family="Segoe UI", size=9, overstrike=1)
        self.f_small = tkfont.Font(family="Segoe UI", size=8)
        self.f_chip = tkfont.Font(family="Segoe UI Semibold", size=8)
        self.f_head = tkfont.Font(family="Segoe UI Semibold", size=10)
        self.f_sem = tkfont.Font(family="Segoe UI Semibold", size=9)
        self.f_tiny = tkfont.Font(family="Segoe UI Semibold", size=7)
        win.bind("<Escape>", lambda e: self.on_close())
        # Clicks are hit-tested by hand instead of tag_bind: after a redraw
        # Tk forgets the item under a still cursor, so a second click on the
        # same spot (undo) would otherwise do nothing.
        self.canvas.bind("<Button-1>", self._press, add="+")
        self.canvas.bind("<B1-Motion>", self._motion)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        # A quick second click is just another click (undo); never a browser.
        self.canvas.bind("<Double-Button-1>", self._press, add="+")
        win.withdraw()

    # ---------- theme ----------

    @property
    def theme_name(self):
        n = task_data.config().get("theme", "potion")
        return n if n in art.THEMES else "potion"

    @property
    def th(self):
        return art.theme(self.theme_name)

    def _cycle_theme(self):
        cfg = task_data.config()
        i = THEME_ORDER.index(self.theme_name) if self.theme_name in THEME_ORDER else 0
        cfg["theme"] = THEME_ORDER[(i + 1) % len(THEME_ORDER)]
        task_data._write(task_data.CONFIG_FILE, cfg)
        self.render()

    # ---------- images ----------

    def _photo(self, key, make):
        key = (self.theme_name,) + tuple(key)
        ph = self._cache.get(key)
        if ph is None:
            ph = self._cache[key] = ImageTk.PhotoImage(make())
        return ph

    # ---------- hit testing / drag ----------

    def _dispatch(self, e, table):
        c = self.canvas
        for item in reversed(c.find_overlapping(e.x, e.y, e.x, e.y)):
            for tag in c.gettags(item):
                if tag in table:
                    table[tag]()
                    return

    def _row_at(self, x, y):
        c = self.canvas
        for item in reversed(c.find_overlapping(x, y, x, y)):
            for tag in c.gettags(item):
                if tag in self._rows:
                    return self._rows[tag]
        return None

    def _press(self, e):
        if self.view == "focus":
            return self._fpress(e)
        t = self._row_at(e.x, e.y)
        if t is not None:
            self._drag = {"t": t, "x": e.x, "y": e.y, "on": False}
            return
        self._drag = None
        self._dispatch(e, self._click)

    def _col_of_x(self, x):
        (_a, l1), (r0, _b) = self._cols
        return 0 if x < (l1 + r0) / 2 else 1

    def _in_done(self, y):
        return bool(self._done_zone) and self._done_zone[0] <= y <= self._done_zone[1]

    def _target_at(self, x, y):
        if self._in_done(y):
            return "Done"
        ci = self._col_of_x(x)
        secs = [b for b in self._sec_bounds if self._sec_col.get(b[0]) == ci]
        if not secs:
            return None
        if y < secs[0][1]:
            return secs[0][0]
        for sec, y0, y1 in secs:
            if y0 <= y < y1:
                return sec
        return secs[-1][0]

    def _motion(self, e):
        d = self._drag
        if d is None:
            return
        if d.get("focus"):
            return self._fmotion(d, e)
        dp, c = self.dp, self.canvas
        if not d["on"]:
            if abs(e.x - d["x"]) < dp(5) and abs(e.y - d["y"]) < dp(5):
                return
            d["on"] = True
            d["lx"], d["ly"] = d["x"], d["y"]
            self._start_drag_visuals(d, e)
        c.move("ghost", e.x - d["lx"], e.y - d["ly"])
        d["lx"], d["ly"] = e.x, e.y
        target = self._flow_target(d, e.x, e.y)
        d["cur_y"] = e.y
        idx = self._drop_index(d, target, e.y)
        if (target, idx) != (d.get("target"), d.get("index")):
            d["target"], d["index"] = target, idx
            self._reflow(d, target)

    def _home_section(self, t):
        for sec, rows in self._sec_rows.items():
            if any(r["id"] == t["id"] for r, _ in rows):
                return sec
        return None

    def _start_drag_visuals(self, d, e):
        """Lift the card out of its row: the row turns into an empty socket,
        the card floats up on a shadow and follows the cursor."""
        dp, c, th = self.dp, self.canvas, self.th
        home = self._home_section(d["t"])
        d["ocol"] = self._sec_col.get(home, self._col_of_x(e.x))
        x0, x1 = self._cols[d["ocol"]]
        rw, rh = x1 - x0, dp(26)
        tag = "row_" + d["t"]["id"]
        ry = self._row_y.get(tag, e.y - rh // 2)
        c.itemconfigure(tag, state="hidden")

        pad = dp(10)
        shadow = self._photo(("lshadow", rw, rh, pad), lambda: art.lift_shadow(rw, rh, dp(9), pad))
        c.create_image(x0 - pad, ry - pad + dp(3), image=shadow, anchor="nw", tags=("ghost", "gshadow"))
        a0, a1 = th["accent"]
        img = self._photo(("ghost", rw, rh), lambda: art.gel(rw, rh, a0, a1, r=dp(9), alpha=245))
        c.create_image(x0, ry, image=img, anchor="nw", tags=("ghost", "gcard"))
        title = self._fit(d["t"].get("title") or "Untitled", self.f_body, rw - dp(28))
        c.create_text(x0 + dp(14), ry + rh // 2, text=title, anchor="w", fill=CHIP_INK,
                      font=self.f_body, tags=("ghost", "gcard"))

        # Lift: card rises, shadow drops and spreads, over ~100ms.
        def lift(step=0):
            if self._drag is not d or step >= 4:
                return
            c.move("gcard", 0, -dp(1))
            c.move("gshadow", 0, dp(1))
            c.after(25, lambda: lift(step + 1))
        lift()

        if self._done_zone:
            z0, z1 = self._done_zone
            zx0, zx1 = self._cols[0][0], self._cols[1][1]
            zw = zx1 - zx0
            zimg = self._photo(("zone", zw, z1 - z0, False),
                               lambda: art.zone(zw, z1 - z0, th, dp(9), False))
            c.create_image(zx0, z0, image=zimg, anchor="nw", tags=("dz", "dz_bg"))
            c.create_text(zx0 + zw // 2, (z0 + z1) // 2, text="Done", fill=th["text"],
                          font=self.f_chip, tags=("dz",))
            c.itemconfigure("entry_ui", state="hidden")
        c.tag_raise("ghost")
        c.configure(cursor="fleur")

        # Everything that can slide: rows + section headers, per column.
        top = min(b[1] for b in self._sec_bounds)
        bot = max(b[2] for b in self._sec_bounds)
        d["rh"], d["ry"] = rh, ry
        d["flow"] = {}
        skip = {"ghost", "slot", "hl", "dz", "dz_bg", tag}
        for item in c.find_all():
            if skip & set(c.gettags(item)):
                continue
            co = c.coords(item)
            if len(co) >= 2 and top <= co[1] < bot:
                # key y, current, target offset, column
                d["flow"][item] = [co[1], 0.0, 0.0, self._col_of_x(co[0])]
        d["target"] = self._flow_target(d, e.x, e.y)
        d["cur_y"] = e.y
        d["index"] = self._drop_index(d, d["target"], e.y)
        self._reflow(d, d["target"])

    def _collapsed(self, d, y, ci=None):
        """y with the lifted card's row removed (rows below it, in its own
        column, slide up)."""
        if ci is not None and ci != d.get("ocol"):
            return y
        return y - d["rh"] if y >= d["ry"] + d["rh"] else y

    def _drop_index(self, d, sec, y):
        """Where in `sec` the card goes: the slot under the cursor. Snoozed
        stays sorted by wake date, so there it's where the date puts it."""
        if sec in (None, "Done"):
            return None
        t = d["t"]
        rows = [(r, ry) for r, ry in self._sec_rows.get(sec, []) if r["id"] != t["id"]]
        if sec == "Snoozed":
            until = (date.today() + timedelta(days=14)).isoformat()
            return sum(1 for r, _ in rows if (r.get("snoozed_until") or "") <= until)
        ci = self._sec_col.get(sec)
        half = d["rh"] / 2
        return sum(1 for _r, ry in rows if self._collapsed(d, ry, ci) + half < y)

    def _gap_y(self, d, sec):
        """Collapsed y of the gap for the current drop index in `sec`."""
        i = d.get("index")
        if i is None:
            return None
        if sec == "Snoozed" and not self._open_snoozed:
            return None
        ci = self._sec_col.get(sec)
        t = d["t"]
        rows = [(r, y) for r, y in self._sec_rows.get(sec, []) if r["id"] != t["id"]]
        if i < len(rows):
            return self._collapsed(d, rows[i][1], ci)
        if rows:
            return self._collapsed(d, rows[-1][1], ci) + d["rh"]
        for s_, y0, _y1 in self._sec_bounds:
            if s_ == sec:
                return self._collapsed(d, y0, ci) + self.dp(28)
        return None

    def _flow_target(self, d, x, y):
        """Drop target: the column under the cursor, judged on its collapsed
        layout plus the open gap."""
        if self._in_done(y):
            return "Done"
        ci = self._col_of_x(x)
        g = d.get("gap") if self._sec_col.get(d.get("target")) == ci else None
        bounds = []
        for sec, y0, y1 in self._sec_bounds:
            if self._sec_col.get(sec) != ci:
                continue
            a, b = self._collapsed(d, y0, ci), self._collapsed(d, y1, ci)
            if g is not None:
                if a >= g and sec != d.get("target"):
                    a += d["rh"]
                if b >= g:
                    b += d["rh"]
            bounds.append((sec, a, b))
        if not bounds:
            return None
        if y < bounds[0][1]:
            return bounds[0][0]
        for sec, a, b in bounds:
            if a <= y < b:
                return sec
        return bounds[-1][0]

    def _reflow(self, d, target):
        """Slide rows: close the lifted card's spot, open a gap where it lands."""
        dp, c, th = self.dp, self.canvas, self.th
        rh = d["rh"]
        gap = self._gap_y(d, target) if target not in (None, "Done") else None
        tci = self._sec_col.get(target)
        d["gap"] = gap
        for item, st in d["flow"].items():
            k, ci = st[0], st[3]
            yc = self._collapsed(d, k, ci)
            off = yc - k
            if gap is not None and ci == tci and yc >= gap:
                off += rh
            st[2] = off
        # socket where the card will land
        c.delete("slot")
        if gap is not None:
            x0, x1 = self._cols[tci]
            rw = x1 - x0
            sl = self._photo(("slot", rw, rh), lambda: art.slot(rw, rh, th, dp(8)))
            c.create_image(x0, gap, image=sl, anchor="nw", tags=("slot",))
        # ring around the target section, at its new size
        c.delete("hl")
        if self._done_zone:
            z0, z1 = self._done_zone
            zx0, zx1 = self._cols[0][0], self._cols[1][1]
            zw = zx1 - zx0
            hot = target == "Done"
            zimg = self._photo(("zone", zw, z1 - z0, hot),
                               lambda: art.zone(zw, z1 - z0, th, dp(9), hot))
            c.itemconfigure("dz_bg", image=zimg)
        for sec, y0, y1 in self._sec_bounds:
            if sec == target and gap is not None:
                x0, x1 = self._cols[tci]
                rw = x1 - x0
                a = self._collapsed(d, y0, tci)
                b = self._collapsed(d, y1, tci) + rh
                col = art.SECTION_COLORS[sec]
                img = self._photo(("ring", rw, b - a, sec),
                                  lambda: art.outline(rw, b - a, col, dp(9)))
                c.create_image(x0, a, image=img, anchor="nw", tags=("hl",))
        c.tag_raise("ghost")
        if not d.get("anim"):
            d["anim"] = True
            self._flow_tick(d)

    def _flow_tick(self, d):
        """Ease every row toward its target offset (~120ms)."""
        if self._drag is not d:
            return
        c, moving = self.canvas, False
        for item, st in d["flow"].items():
            diff = st[2] - st[1]
            if abs(diff) < 0.6:
                step = diff
            else:
                step = diff * 0.35
                moving = True
            if step:
                st[1] += step
                c.move(item, 0, step)
        if moving:
            c.after(16, lambda: self._flow_tick(d))
        else:
            d["anim"] = False

    def _highlight(self, target):
        dp, c, th = self.dp, self.canvas, self.th
        c.delete("hl")
        x0, x1 = self._list_x
        rw = x1 - x0
        if self._done_zone:
            z0, z1 = self._done_zone
            hot = target == "Done"
            zimg = self._photo(("zone", rw, z1 - z0, hot),
                               lambda: art.zone(rw, z1 - z0, th, dp(9), hot))
            c.itemconfigure("dz_bg", image=zimg)
        for sec, y0, y1 in self._sec_bounds:
            if sec == target:
                col = art.SECTION_COLORS[sec]
                img = self._photo(("ring", rw, y1 - y0, sec),
                                  lambda: art.outline(rw, y1 - y0, col, dp(9)))
                c.create_image(x0, y0, image=img, anchor="nw", tags=("hl",))
        c.tag_raise("ghost")

    def _release(self, e):
        d, self._drag = self._drag, None
        if d is None:
            return
        if d.get("focus"):
            return self._frelease(d, e)
        c = self.canvas
        if not d["on"]:
            tag = "row_" + d["t"]["id"]
            rx0 = self._row_x.get(tag, 0)
            if e.x - rx0 <= self.dp(32):
                self._toggle(d["t"])          # the bubble: complete / undo
            else:
                self._toggle_view(d["t"])     # the rest of the row: view it
            return
        c.delete("ghost")
        c.delete("slot")
        c.delete("hl")
        c.configure(cursor="")
        target = d.get("target", self._target_at(e.x, e.y))
        idx = d.get("index")
        if target in task_data.SECTION_ORDER and idx is not None:
            ids = [r["id"] for r, _ in self._sec_rows.get(target, []) if r["id"] != d["t"]["id"]]
            ids.insert(min(idx, len(ids)), d["t"]["id"])
            task_data.save_order(target, ids)
        if target == "Done":
            self._finish(d["t"])
        elif target:
            self._move_to_section(d["t"], target)
        else:
            self.render()

    def _rehover(self):
        """Re-apply hover to whatever is under the cursor after a redraw."""
        c = self.canvas
        try:
            x = c.winfo_pointerx() - c.winfo_rootx()
            y = c.winfo_pointery() - c.winfo_rooty()
            if 0 <= x < c.winfo_width() and 0 <= y < c.winfo_height():
                c.event_generate("<Motion>", x=x, y=y)
        except Exception:
            pass

    # ---------- show / hide ----------

    def show(self):
        self.visible = True
        self._checked = {}
        self.render()
        self._refresh_asks()
        self._prewarm_chats()
        self.win.deiconify()
        self.win.attributes("-topmost", True)
        self.store.push_async(then=lambda: self.host.root.after(0, self.render))

    def hide(self):
        self.visible = False
        self._ask_open = None
        self._hide_pop()
        self._hide_view()
        if self._form is not None:
            f, self._form = self._form, None
            try:
                f.win.destroy()
            except Exception:
                pass
        try:
            self.win.withdraw()
        except Exception:
            pass

    def owns(self, widget):
        try:
            top = widget.winfo_toplevel() if widget is not None else None
            pw = getattr(self, "_pop_win", None)
            vw = getattr(self, "_view_win", None)
            return top is not None and (top is self.win or top is pw or top is vw or (
                self._form is not None and top is self._form.win))
        except Exception:
            return False

    # ---------- actions ----------

    def _commit(self):
        self.render()
        self.store.push_async(then=lambda: self.host.root.after(0, self.render))

    def _toggle(self, t):
        done = task_data.config().get("done_status", task_data.DEFAULT_DONE)
        ck = self._checked.pop(t["id"], None)
        if ck:
            self.store.move(t, ck["prev"])
        else:
            self._checked[t["id"]] = {"prev": t["status"], "to": done}
            self.store.move(t, done)
            self._mark_done(t)
        self._commit()

    def _mark_done(self, t):
        self._last_done = {"t": t, "at": time.time()}
        self.host.root.after(10500, self._expire_undo)

    def _expire_undo(self):
        if self._last_done and time.time() - self._last_done["at"] >= 10:
            self._last_done = None
            self.render()

    def _undo_done(self):
        ld, self._last_done = self._last_done, None
        if not ld:
            return
        t = ld["t"]
        ck = self._checked.pop(t["id"], None)
        prev = ck["prev"] if ck else t.get("orig_status") or t.get("status")
        done = task_data.config().get("done_status", task_data.DEFAULT_DONE)
        # It may already be Done in Notion (live sync), so move it back explicitly.
        self.store.move(dict(t, status=done, orig_status=done), prev)
        self._commit()

    def _finish(self, t):
        self._mark_done(t)
        done = task_data.config().get("done_status", task_data.DEFAULT_DONE)
        ck = self._checked.pop(t["id"], None)
        prev = ck["prev"] if ck else t["status"]
        self._checked[t["id"]] = {"prev": prev, "to": done}
        self.store.move(t, done)
        self._commit()

    def _move_to_section(self, t, sec):
        today = date.today().isoformat()
        is_snoozed = (t.get("snoozed_until") or "") > today
        if sec == "Snoozed":
            if not is_snoozed:
                self._checked.pop(t["id"], None)
                self.store.snooze(t, (date.today() + timedelta(days=14)).isoformat())
            self.render()
            return
        if is_snoozed:
            self.store.snooze(t, None)       # dragged out of Snoozed: wake it
            t = dict(t, snoozed_until=None)
            if task_data.section_of(t["status"]) == sec:
                self.render()
                return
        ck = self._checked.pop(t["id"], None)
        cur = ck["prev"] if ck else t["status"]
        if task_data.section_of(cur) == sec and not ck:
            self.render()
            return
        orig = t.get("orig_status", cur)
        if task_data.section_of(orig) == sec:
            target = orig            # back home keeps the exact status (e.g. In progress)
        elif sec == "With dev":
            target = task_data.config().get("dev_status", task_data.DEFAULT_DEV)
        else:
            target = task_data.SECTION_STATUS[sec]
        self.store.move(t, target)
        self._commit()

    def _add(self, _e=None):
        """Quick-add opens the New task form, with what you typed as the title."""
        text = ""
        if self._entry is not None and not self._entry._placeholder:
            text = self._entry.get().strip()
        if self._form is not None:
            self._form.lift()
            return
        self._form = NewTaskForm(self, text, on_done=self._form_done)

    def _form_done(self, data):
        self._form = None
        if data:
            self.store.add(**data)
            if self._entry is not None:
                self._entry.delete(0, "end")
            self._commit()
        try:
            self.win.focus_force()
        except Exception:
            pass

    @property
    def busy(self):
        """True while the New task form (or its file picker) is open, so a
        click-away doesn't close the panels under it."""
        return self._form is not None

    def _open(self, url):
        if url:
            webbrowser.open(url)

    # ---------- drawing helpers ----------

    def _fit(self, text, font, maxw):
        if font.measure(text) <= maxw:
            return text
        while text and font.measure(text + "…") > maxw:
            text = text[:-1]
        return text.rstrip() + "…"

    def _hover(self, tag, on_img, off_img):
        c = self.canvas
        c.tag_bind(tag, "<Enter>", lambda e: (c.itemconfigure(tag + "_bg", image=on_img),
                                               c.configure(cursor="hand2")))
        c.tag_bind(tag, "<Leave>", lambda e: (c.itemconfigure(tag + "_bg", image=off_img),
                                               c.configure(cursor="")))

    def _blank(self, w, h):
        return self._photo(("blank", w, h), lambda: Image.new("RGBA", (w, h), (0, 0, 0, 1)))

    def _chevron(self, x, y, opened, color, tags=()):
        """Small chevron; points down when folded, flips 180° when open."""
        dp, k = self.dp, self.dp(4)
        pts = (x - k, y + k // 2, x, y - k // 2, x + k, y + k // 2) if opened else \
              (x - k, y - k // 2, x, y + k // 2, x + k, y - k // 2)
        self.canvas.create_line(*pts, fill=color, width=max(1, dp(1.5)), capstyle="round",
                                joinstyle="round", tags=tags)

    def _header(self, name, count, x0, x1, y, head_h, color=None, toggle=None, opened=False):
        dp, c, th = self.dp, self.canvas, self.th
        col = color or art.SECTION_COLORS[name]
        label = f"{name}  {count}"
        cw_, ch_ = self.f_chip.measure(label) + dp(18), dp(19)
        cy = y + head_h // 2 + dp(2)
        chip = self._photo(("chip", name, cw_, ch_),
                           lambda: art.gel(cw_, ch_, art._lighter(col, 0.35), col))
        tag = "hdr_" + name
        c.create_image(x0 + dp(4), cy, image=chip, anchor="w", tags=(tag,))
        c.create_text(x0 + dp(4) + cw_ // 2, cy, text=label, fill=CHIP_INK, font=self.f_chip, tags=(tag,))
        lx = x0 + dp(4) + cw_ + dp(8)
        rx = x1 - dp(8) - (dp(22) if toggle else 0)
        if rx > lx:
            lw = rx - lx
            line = self._photo(("fade", name, lw), lambda: _fade_line(lw, max(1, dp(1)), col))
            c.create_image(lx, cy, image=line, anchor="w", tags=(tag,))
        if toggle:
            self._chevron(x1 - dp(16), cy, opened, th["dim"], (tag,))
            c.create_image(x0, y, image=self._blank(x1 - x0, head_h), anchor="nw", tags=(tag,))
            c.tag_lower(c.find_withtag(tag)[-1], c.find_withtag(tag)[0])
            self._click[tag] = toggle
            c.tag_bind(tag, "<Enter>", lambda e: c.configure(cursor="hand2"))
            c.tag_bind(tag, "<Leave>", lambda e: c.configure(cursor=""))

    STATUS_NAMES = {"In  Development from Design": "In coding", "Not started": "To do",
                    "In Design": "Designing"}

    def _wait_row(self, qe, x0, y, x1, row_h):
        dp, c, th = self.dp, self.canvas, self.th
        if qe.get("op") == "create":
            what = "New card"
        else:
            what = "→ " + self.STATUS_NAMES.get(qe.get("to"), qe.get("to") or "")
        bw, bh = self.f_small.measure("Undo") + dp(20), dp(20)
        bx = x1 - dp(6) - bw
        tag = "undo_" + qe["id"]
        glass_top = tuple(min(255, v + 40) for v in th["top"])
        off = self._photo(("undo", bw, bh, 0), lambda: art.gel(bw, bh, glass_top, th["bot"], alpha=210))
        a0, a1 = th["accent"]
        on = self._photo(("undo", bw, bh, 1), lambda: art.gel(bw, bh, a0, a1))
        cy = y + row_h // 2
        c.create_image(bx, cy - bh // 2, image=off, anchor="nw", tags=(tag, tag + "_bg"))
        c.create_text(bx + bw // 2, cy, text="Undo", fill=th["text"], font=self.f_small,
                      tags=(tag, tag + "_t"))
        c.tag_bind(tag, "<Enter>", lambda e: (c.itemconfigure(tag + "_bg", image=on),
                                              c.itemconfigure(tag + "_t", fill=CHIP_INK),
                                              c.configure(cursor="hand2")))
        c.tag_bind(tag, "<Leave>", lambda e: (c.itemconfigure(tag + "_bg", image=off),
                                              c.itemconfigure(tag + "_t", fill=th["text"]),
                                              c.configure(cursor="")))
        self._click[tag] = lambda: self._undo(qe)
        rx = bx - dp(10)
        c.create_text(rx, cy, text=what, anchor="e", fill=th["moved"], font=self.f_small)
        lx = x0 + dp(12)
        maxw = rx - self.f_small.measure(what) - dp(10) - lx
        c.create_text(lx, cy, text=self._fit(qe.get("title") or "Untitled", self.f_body, maxw),
                      anchor="w", fill=th["text"], font=self.f_body)

    def _toggle_snoozed(self):
        self._open_snoozed = not self._open_snoozed
        self.render()

    def _toggle_waiting(self):
        self._open_waiting = not self._open_waiting
        self.render()

    def _undo(self, qe):
        self.store.unqueue(qe["id"])
        self._checked.pop(qe["id"], None)
        self.render()

    # ---------- "Do today" suggestions ----------

    SG_COLOR = (255, 206, 110)   # candle gold

    def _suggestions(self):
        try:
            import json
            return json.loads((task_data.STATE_DIR / "suggestions.json").read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _wrap(self, text, font, width):
        words, lines, cur = (text or "").split(), [], ""
        for w in words:
            nxt = (cur + " " + w).strip()
            if cur and font.measure(nxt) > width:
                lines.append(cur)
                cur = w
            else:
                cur = nxt
        if cur:
            lines.append(cur)
        return lines or [""]

    def _sg_detail(self, it, width):
        """Wrapped lines for an opened suggestion: why, then the steps."""
        dp = self.dp
        out = [("why", ln) for ln in self._wrap(it.get("why"), self.f_small, width)]
        for i, st in enumerate(it.get("steps") or []):
            for j, ln in enumerate(self._wrap(st, self.f_small, width - dp(14))):
                out.append(("step", (f"{i + 1}." if j == 0 else "", ln)))
        return out

    def _sg_height(self, sg, list_w, head_h, row_h):
        items = sg.get("items") or []
        if not items and not sg.get("error") and not self._sg_busy:
            return head_h            # header with a refresh button, nothing else
        h = head_h
        if self._sg_fold:
            return h
        lh = self.f_small.metrics("linespace") + self.dp(2)
        for i, it in enumerate(items):
            h += row_h
            if self._sg_open == i:
                h += len(self._sg_detail(it, list_w - self.dp(44))) * lh + self.dp(10)
        return h + self.dp(4)

    def _draw_today(self, sg, x0, x1, y, head_h, row_h):
        dp, c, th = self.dp, self.canvas, self.th
        items = sg.get("items") or []
        col = self.SG_COLOR
        is_today = sg.get("date") == date.today().isoformat()
        label = "Do today" if (is_today or not items) else "Suggested"
        cw_, ch_ = self.f_chip.measure(label) + dp(18), dp(19)
        cy = y + head_h // 2 + dp(2)
        chip = self._photo(("chip", "sg", label, cw_, ch_),
                           lambda: art.gel(cw_, ch_, art._lighter(col, 0.35), col))
        c.create_image(x0 + dp(4), cy, image=chip, anchor="w", tags=("sg_head",))
        c.create_text(x0 + dp(4) + cw_ // 2, cy, text=label, fill=CHIP_INK, font=self.f_chip,
                      tags=("sg_head",))
        if items:
            self._click["sg_head"] = self._toggle_sg_fold
            self._chevron(x0 + dp(4) + cw_ + dp(12), cy, not self._sg_fold, th["dim"], ("sg_head",))
        # right side: status + refresh
        rx = x1 - dp(6)
        if self._sg_busy:
            msg = "Thinking…"
        elif sg.get("error") and (sg.get("error_at") or 0) >= (sg.get("generated_at") or 0):
            msg = sg["error"]
        else:
            msg = ""
        if not self._sg_busy:
            rw = self._refresh_btn("sg_ref", rx, cy, self._refresh_suggestions)
            rx -= rw + dp(8)
        if msg:
            c.create_text(rx, cy, text=self._fit(msg, self.f_small, dp(130)), anchor="e",
                          fill=th["wait"] if not self._sg_busy else th["dim"], font=self.f_small)
        y += head_h
        if self._sg_fold or not items:
            return y
        lh = self.f_small.metrics("linespace") + dp(2)
        gold = _hex(col)
        for i, it in enumerate(items):
            tag = f"sg_{i}"
            opened = self._sg_open == i
            c.create_image(x0, y, image=self._blank(x1 - x0, row_h), anchor="nw", tags=(tag,))
            c.create_text(x0 + dp(14), y + row_h // 2, text=f"{i + 1}", anchor="w", fill=gold,
                          font=self.f_chip, tags=(tag,))
            c.create_text(x0 + dp(30), y + row_h // 2,
                          text=self._fit(it.get("title", ""), self.f_body, x1 - x0 - dp(64)),
                          anchor="w", fill=th["text"], font=self.f_body, tags=(tag,))
            self._chevron(x1 - dp(16), y + row_h // 2, opened, th["dim"], (tag,))
            self._click[tag] = lambda i=i: self._toggle_sg(i)
            c.tag_bind(tag, "<Enter>", lambda e: c.configure(cursor="hand2"))
            c.tag_bind(tag, "<Leave>", lambda e: c.configure(cursor=""))
            y += row_h
            if opened:
                ty = y + dp(2)
                for kind, val in self._sg_detail(it, x1 - x0 - dp(44)):
                    if kind == "why":
                        c.create_text(x0 + dp(30), ty, text=val, anchor="nw", fill=th["dim"],
                                      font=self.f_small)
                    else:
                        num, ln = val
                        if num:
                            c.create_text(x0 + dp(30), ty, text=num, anchor="nw", fill=gold,
                                          font=self.f_small)
                        c.create_text(x0 + dp(44), ty, text=ln, anchor="nw", fill=th["text"],
                                      font=self.f_small)
                    ty += lh
                y = ty + dp(8)
        return y + dp(4)

    def _refresh_btn(self, tag, rx, cy, fn):
        """Refresh icon (Windows' own Segoe Fluent glyph, crisp at any
        scale) right-aligned at rx; returns the width it takes."""
        dp, c, th = self.dp, self.canvas, self.th
        if not hasattr(self, "f_icon"):
            fam = "Segoe Fluent Icons" if "Segoe Fluent Icons" in tkfont.families() else "Segoe MDL2 Assets"
            self.f_icon = tkfont.Font(family=fam, size=9)
        hit = dp(24)
        c.create_image(rx - hit, cy - hit // 2, image=self._blank(hit, hit), anchor="nw", tags=(tag,))
        c.create_text(rx - hit // 2, cy, text="\uE72C", font=self.f_icon, fill=th["dim"],
                      anchor="center", tags=(tag, tag + "_ic"))
        self._click[tag] = fn
        c.tag_bind(tag, "<Enter>", lambda e: (c.itemconfigure(tag + "_ic", fill=th["text"]),
                                              c.configure(cursor="hand2")))
        c.tag_bind(tag, "<Leave>", lambda e: (c.itemconfigure(tag + "_ic", fill=th["dim"]),
                                              c.configure(cursor="")))
        return hit

    def _toggle_sg(self, i):
        self._sg_open = None if self._sg_open == i else i
        self.render()

    def _toggle_sg_fold(self):
        self._sg_fold = not self._sg_fold
        self.render()

    CHECKIN = Path.home() / ".claude" / "scheduled-tasks" / "tian-tasks-checkin" / "SKILL.md"

    def _check_now(self):
        """The morning check-in, on demand: sync Notion and Google Chat here
        right away, then open a Claude session that runs the full check-in
        (asks about cards, moves finished ones, fills them in)."""
        if getattr(self, "_check_busy", False):
            return
        import os
        import threading
        import urllib.parse
        self._check_busy = True
        self.render()
        if self.CHECKIN.exists():
            q = (f"Run my task check-in now, same as the morning one: follow {self.CHECKIN} "
                 "step by step.")
            url = "claude://code/new?" + urllib.parse.urlencode(
                {"q": q, "folder": str(Path.home() / ".claude"), "source": "desktop_action"})
            try:
                os.startfile(url)
            except Exception:
                pass

        def run():
            try:
                self.store.sync()
            except Exception:
                pass

            def after():
                self._check_busy = False
                self.render()
                self._refresh_asks(force=True)
                self._refresh_suggestions()
            try:
                self.host.root.after(0, after)
            except Exception:
                pass
        threading.Thread(target=run, daemon=True).start()

    def _refresh_suggestions(self):
        if self._sg_busy:
            return
        self._sg_busy = True
        self.render()
        import subprocess
        import sys
        import threading
        script = Path(__file__).resolve().parent / "suggest.py"

        def run():
            try:
                subprocess.run([sys.executable.replace("pythonw.exe", "python.exe"), str(script)],
                               capture_output=True, timeout=240,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except Exception:
                pass
            self._sg_busy = False
            self._sg_open = None
            try:
                self.host.root.after(0, self.render)
            except Exception:
                pass
        threading.Thread(target=run, daemon=True).start()

    # ---------- "Asked of you" (Google Chat) ----------

    ASK_COLOR = (120, 210, 255)   # moonlight blue

    def _asks(self):
        import json
        try:
            import integrations
            if not integrations.enabled(self.host.settings, "gchat"):
                return None          # Google Chat switched off in Settings
        except Exception:
            pass
        if not (task_data.STATE_DIR / "google_token.json").exists():
            return None              # Google Chat not set up: no section at all
        try:
            return json.loads((task_data.STATE_DIR / "chat_asks.json").read_text(encoding="utf-8"))
        except Exception:
            return {"items": []}

    def _ask_lines(self, it, width):
        return self._wrap(it.get("text"), self.f_small, width)

    def _ask_height(self, ak, list_w, head_h, row_h):
        if ak is None:
            return 0
        return head_h + len(ak.get("items") or []) * row_h + self.dp(4)

    def _draw_asks(self, ak, x0, x1, y, head_h, row_h):
        if ak is None:
            return y
        dp, c, th = self.dp, self.canvas, self.th
        items = ak.get("items") or []
        col = self.ASK_COLOR
        label = f"Asked of you  {len(items)}"
        cw_, ch_ = self.f_chip.measure(label) + dp(18), dp(19)
        cy = y + head_h // 2 + dp(2)
        chip = self._photo(("chip", "ask", label, cw_, ch_),
                           lambda: art.gel(cw_, ch_, art._lighter(col, 0.35), col))
        c.create_image(x0 + dp(4), cy, image=chip, anchor="w")
        c.create_text(x0 + dp(4) + cw_ // 2, cy, text=label, fill=CHIP_INK, font=self.f_chip)
        rx = x1 - dp(6)
        if self._ask_busy:
            c.create_text(rx, cy, text="Checking…", anchor="e", fill=th["dim"], font=self.f_small)
        else:
            rw = self._refresh_btn("ask_ref", rx, cy, lambda: self._refresh_asks(force=True))
            err = ak.get("error") if (ak.get("error_at") or 0) >= (ak.get("fetched_at") or 0) else None
            if err:
                c.create_text(rx - rw - dp(12), cy, text=self._fit(err, self.f_small, dp(110)),
                              anchor="e", fill=th["wait"], font=self.f_small)
        y += head_h
        blue = _hex(col)
        self._ask_rows = {}
        for i, it in enumerate(items):
            tag = f"ask_{i}"
            self._ask_rows[it["id"]] = (it, x0, y, x1, row_h)
            c.create_image(x0, y, image=self._blank(x1 - x0, row_h), anchor="nw", tags=(tag,))
            who = self._fit(it.get("from") or "Someone", self.f_chip, dp(70))
            ww = self.f_chip.measure(who)
            c.create_text(x0 + dp(14), y + row_h // 2, text=who, anchor="w", fill=blue,
                          font=self.f_chip, tags=(tag,))
            c.create_text(x0 + dp(22) + ww, y + row_h // 2,
                          text=self._fit(it.get("text", ""), self.f_body, x1 - x0 - ww - dp(58)),
                          anchor="w", fill=th["text"], font=self.f_body, tags=(tag,))
            # Dismiss, always there: a small x at the end of the row.
            xtag = f"{tag}_x"
            xs, xcx, xcy = dp(4), x1 - dp(16), y + row_h // 2
            c.create_image(xcx - dp(11), xcy - dp(11), image=self._blank(dp(22), dp(22)),
                           anchor="nw", tags=(xtag,))
            for a_, b_ in (((-xs, -xs), (xs, xs)), ((-xs, xs), (xs, -xs))):
                c.create_line(xcx + a_[0], xcy + a_[1], xcx + b_[0], xcy + b_[1],
                              fill=th["dim"], width=max(1, dp(1.5)), capstyle="round",
                              tags=(xtag, xtag + "_ln"))
            self._click[xtag] = lambda it=it: self._dismiss_ask(it)
            c.tag_bind(xtag, "<Enter>", lambda e, t=xtag: (c.itemconfigure(t + "_ln", fill=th["text"]),
                                                          c.configure(cursor="hand2")))
            c.tag_bind(xtag, "<Leave>", lambda e, t=xtag: (c.itemconfigure(t + "_ln", fill=th["dim"]),
                                                          c.configure(cursor="")))
            # Hover (or click) the row: the full message floats over the list
            # in a little card. Nothing below moves, so nothing jumps.
            self._click[tag] = lambda it=it: self._toggle_ask(it)
            c.tag_bind(tag, "<Enter>", lambda e, it=it: self._hover_ask(it))
            c.tag_bind(tag, "<Leave>", lambda e: self._unhover_ask())
            y += row_h
        # Keep an open card open across redraws.
        if self._ask_open in self._ask_rows:
            c.after_idle(lambda: self._show_pop(self._ask_open, animate=False))
        else:
            self._ask_open = None
        return y + dp(4)

    # ---- the floating card ----

    def _pop_bg(self, w, h):
        """Opaque rounded card with a soft blue edge."""
        from PIL import ImageDraw
        S = 2
        img = Image.new("RGBA", (w * S, h * S), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        fill = tuple(min(255, v + 10) for v in self.th["input"]) + (255,)
        d.rounded_rectangle([0, 0, w * S - 1, h * S - 1], radius=self.dp(10) * S, fill=fill,
                            outline=self.ASK_COLOR + (170,), width=S)
        return img.resize((w, h), Image.LANCZOS)

    def _show_pop(self, aid, animate=True):
        """Full message in a small card BESIDE the panel (left side, or right
        if there's no room), level with the row. Nothing in the list is
        covered, so you can keep hovering down the list."""
        c, dp, th = self.canvas, self.dp, self.th
        row = getattr(self, "_ask_rows", {}).get(aid)
        if not row or not self.visible:
            self._hide_pop()
            return
        it, x0, ry, x1, row_h = row
        self._ask_open = aid
        w = dp(300)
        pad = dp(12)
        lines = self._ask_lines(it, w - 2 * pad)
        lh = self.f_small.metrics("linespace") + dp(2)
        bh = dp(22)
        who = it.get("from") or "Someone"
        where = it.get("where")
        head = f"{who} · {where}" if where else who
        h = pad + self.f_chip.metrics("linespace") + dp(6) + len(lines) * lh + dp(10) + bh + pad

        # screen position: left of the panel, row-aligned
        self.win.update_idletasks()
        px, py = self.win.winfo_rootx(), self.win.winfo_rooty()
        sx = px - w - dp(8)
        sy = py + ry - dp(6)
        try:
            import sys as _sys
            mwa = getattr(_sys.modules.get("__main__"), "monitor_work_area", None)
            area = mwa(px + dp(20), py + ry) if mwa else None
        except Exception:
            area = None
        side = "left"
        if area:
            left, top, right, bot = area
            if sx < left + dp(4):
                sx = px + self.win.winfo_width() + dp(8)
                side = "right"
            sy = max(top + dp(4), min(sy, bot - h - dp(4)))

        pw = getattr(self, "_pop_win", None)
        if pw is None or not pw.winfo_exists():
            pw = self._pop_win = tk.Toplevel(self.win)
            pw.overrideredirect(True)
            pw.attributes("-topmost", True)
            try:
                pw.attributes("-transparentcolor", self.key)
            except tk.TclError:
                pass
            pw.configure(bg=self.key)
            self._pop_c = tk.Canvas(pw, bg=self.key, highlightthickness=0, bd=0)
            self._pop_c.pack()
        pc = self._pop_c
        pc.delete("all")
        pc.configure(width=w, height=h)
        bg = self._photo(("popbg", w, h), lambda: art.flatten(self._pop_bg(w, h), (255, 0, 255)))
        pc.create_image(0, 0, image=bg, anchor="nw")
        ty = pad
        pc.create_text(pad, ty, text=self._fit(head, self.f_chip, w - 2 * pad), anchor="nw",
                       fill=_hex(self.ASK_COLOR), font=self.f_chip)
        ty += self.f_chip.metrics("linespace") + dp(6)
        for ln in lines:
            pc.create_text(pad, ty, text=ln, anchor="nw", fill=th["text"], font=self.f_small)
            ty += lh
        ty += dp(10)
        ax = pad
        col = self.ASK_COLOR
        acts = [("Make task", lambda it=it: (self._hide_pop(), self._ask_to_task(it))),
                ("Open chat", lambda it=it: self._open(it.get("link")))]
        for j, (name, fn) in enumerate(acts):
            atag = f"a{j}"
            bw = self.f_small.measure(name) + dp(18)
            if j == 0:
                a0, a1 = art._lighter(col, 0.35), col
                img = self._photo(("askbtn", name, bw, bh), lambda bw=bw, a0=a0, a1=a1:
                                  art.gel(bw, bh, a0, a1))
            else:
                img = self._photo(("askbtn2", name, bw, bh), lambda bw=bw:
                                  art.input_frame(bw, bh, th, dp(7), True))
            pc.create_image(ax, ty, image=img, anchor="nw", tags=(atag,))
            pc.create_text(ax + bw // 2, ty + bh // 2, text=name,
                           fill=CHIP_INK if j == 0 else th["text"], font=self.f_small, tags=(atag,))
            pc.tag_bind(atag, "<Button-1>", lambda e, fn=fn: fn())
            pc.tag_bind(atag, "<Enter>", lambda e: pc.configure(cursor="hand2"))
            pc.tag_bind(atag, "<Leave>", lambda e: pc.configure(cursor=""))
            ax += bw + dp(6)

        if animate and side == "left":
            pw.geometry(f"{w}x{h}+{sx + dp(8)}+{sy}")
        elif animate:
            pw.geometry(f"{w}x{h}+{sx - dp(8)}+{sy}")
        else:
            pw.geometry(f"{w}x{h}+{sx}+{sy}")
        pw.deiconify()
        pw.lift()
        self._pop_rect = (sx, sy, sx + w, sy + h)
        self._ask_box = (x0, ry, x1, ry + row_h)      # the row, in panel coords
        if animate:
            start = sx + (dp(8) if side == "left" else -dp(8))

            def slide(step=0, cur=start):
                if self._ask_open != aid or step > 4:
                    return
                nxt = sx if step == 4 else round(cur + (sx - cur) * 0.5)
                try:
                    pw.geometry(f"+{nxt}+{sy}")
                except Exception:
                    return
                c.after(14, lambda: slide(step + 1, nxt))
            slide()
        if not self._ask_watching:
            self._ask_watching = True
            c.after(120, self._ask_watch)

    def _hide_pop(self):
        pw = getattr(self, "_pop_win", None)
        if pw is not None:
            try:
                pw.withdraw()
            except Exception:
                pass
        self._ask_box = None
        self._pop_rect = None

    def _toggle_ask(self, it):
        if self._ask_hover_after:
            self.canvas.after_cancel(self._ask_hover_after)
            self._ask_hover_after = None
        if self._ask_open == it["id"]:
            self._ask_open = None
            self._hide_pop()
        else:
            self._show_pop(it["id"])

    def _hover_ask(self, it):
        self.canvas.configure(cursor="hand2")
        if self._ask_hover_after:
            self.canvas.after_cancel(self._ask_hover_after)
        if self._ask_open == it["id"]:
            return
        # already showing another one: switch right away; otherwise a short delay
        delay = 40 if self._ask_open else 220
        self._ask_hover_after = self.canvas.after(delay, lambda: self._show_pop(it["id"]))

    def _unhover_ask(self):
        self.canvas.configure(cursor="")
        if self._ask_hover_after:
            self.canvas.after_cancel(self._ask_hover_after)
            self._ask_hover_after = None

    def _ask_watch(self):
        """Hide the card once the mouse is off its row and off the card."""
        if self._ask_open is None or not self.visible:
            self._ask_watching = False
            self._hide_pop()
            return
        if self._drag is None and self._form is None:
            c = self.canvas
            try:
                sx, sy = c.winfo_pointerx(), c.winfo_pointery()
                px, py = sx - c.winfo_rootx(), sy - c.winfo_rooty()
            except Exception:
                self._ask_watching = False
                return
            pad = self.dp(6)
            b, r = self._ask_box, getattr(self, "_pop_rect", None)
            on_row = b and b[0] - pad <= px <= b[2] + pad and b[1] - pad <= py <= b[3] + pad
            on_card = r and r[0] - pad <= sx <= r[2] + pad and r[1] - pad <= sy <= r[3] + pad
            # the gap between the panel and the card counts too, so you can cross it
            in_gap = (r and b and min(r[2], c.winfo_rootx()) - pad <= sx <= max(r[0], c.winfo_rootx() + c.winfo_width()) + pad
                      and min(r[1], c.winfo_rooty() + b[1]) - pad <= sy <= max(r[3], c.winfo_rooty() + b[3]) + pad
                      and not (c.winfo_rootx() + self.dp(4) <= sx <= c.winfo_rootx() + c.winfo_width() - self.dp(4)))
            if not (on_row or on_card or in_gap):
                self._ask_open = None
                self._hide_pop()
                self._ask_watching = False
                return
        self.canvas.after(120, self._ask_watch)

    def _dismiss_ask(self, it):
        import json
        seen_p = task_data.STATE_DIR / "chat_seen.json"
        try:
            seen = json.loads(seen_p.read_text(encoding="utf-8"))
        except Exception:
            seen = []
        seen.append(it["id"])
        task_data._write(seen_p, seen[-500:])
        p = task_data.STATE_DIR / "chat_asks.json"
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            d["items"] = [x for x in d.get("items", []) if x["id"] != it["id"]]
            task_data._write(p, d)
        except Exception:
            pass
        self._ask_open = None
        self.render()

    def _ask_to_task(self, it):
        if self._form is not None:
            self._form.lift()
            return
        # Draft the title + description from the whole conversation (Claude when
        # signed in, else the conversation itself), then open the form with it.
        import json
        import subprocess
        import sys
        import threading
        first = (it.get("from") or "").split(" ")[0].lower()
        self._ask_busy = True
        self.render()

        def run():
            d = None
            try:
                r = subprocess.run([sys.executable.replace("pythonw.exe", "python.exe"),
                                    str(Path(__file__).resolve().parent / "chat_task.py"), it["id"]],
                                   capture_output=True, text=True, encoding="utf-8", timeout=150,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                d = json.loads(r.stdout.strip().splitlines()[-1])
            except Exception:
                pass
            if not d or d.get("error"):
                d = {"title": it.get("text", "")[:60],
                     "desc": f"{it.get('text', '')}\n\nChat: {it.get('link')}"}

            def open_form():
                self._ask_busy = False
                self.render()
                if self._form is not None:
                    return

                def done(data):
                    if data:
                        self._dismiss_ask(it)
                    self._form_done(data)
                self._form = NewTaskForm(self, d["title"], on_done=done, desc=d["desc"],
                                         assigned_hint=first)
            self.host.root.after(0, open_form)
        threading.Thread(target=run, daemon=True).start()

    def _refresh_asks(self, force=False):
        """Re-read Google Chat in the background (at most every ~10 min on open)."""
        import json
        import subprocess
        import sys
        import threading
        if self._ask_busy or not (task_data.STATE_DIR / "google_token.json").exists():
            return
        try:
            d = json.loads((task_data.STATE_DIR / "chat_asks.json").read_text(encoding="utf-8"))
            age = time.time() - max(d.get("fetched_at") or 0, d.get("error_at") or 0)
        except Exception:
            age = 1e9
        if not force and age < 600:
            return
        self._ask_busy = True
        self.render()
        script = Path(__file__).resolve().parent / "chat_asks.py"
        maker = Path(__file__).resolve().parent / "chat_task.py"
        py = sys.executable.replace("pythonw.exe", "python.exe")

        def run():
            try:
                subprocess.run([py, str(script)], capture_output=True, timeout=120,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                # Real requests become Notion cards on their own (needs Claude
                # signed in; otherwise the daily check-in makes them).
                subprocess.run([py, str(maker), "--auto"], capture_output=True, timeout=600,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except Exception:
                pass
            self._ask_busy = False
            try:
                self.host.root.after(0, self.render)
            except Exception:
                pass
        threading.Thread(target=run, daemon=True).start()

    # ---------- render ----------

    def render(self):
        if not self.visible:
            return
        dp, c, th = self.dp, self.canvas, self.th
        tasks, fetched, queue, snoozed = self.store.snapshot()
        pending = len(queue)
        done = task_data.config().get("done_status", task_data.DEFAULT_DONE)
        cfg = task_data.config()

        if self.view == "focus":
            return self._render_focus(tasks, fetched, queue, snoozed, cfg, done)

        groups = {s: [] for s in task_data.SECTION_ORDER}
        for t in tasks:
            ck = self._checked.get(t["id"])
            if t["status"] == done and not ck:
                continue
            groups[task_data.section_of(ck["prev"] if ck else t["status"])].append(t)
        for sec in groups:
            groups[sec] = task_data.apply_order(sec, groups[sec])

        W = dp(self.W)
        title_h, side = dp(46), dp(10)
        row_h, head_h = dp(26), dp(28)
        pad_top, add_h, pad_bot = dp(4), dp(40), dp(6)
        status_h = dp(38)
        if not queue:
            self._open_waiting = False
        snz_rows = len(snoozed) if self._open_snoozed else 0
        wait_h = (head_h + len(queue) * row_h) if self._open_waiting else 0
        box_top = title_h
        colw = dp(self.COL)
        sg = self._suggestions()
        ak = self._asks()
        left_h = (self._sg_height(sg, colw, head_h, row_h) + self._ask_height(ak, colw, head_h, row_h)
                  + sum(head_h + len(groups[s]) * row_h for s in self.LEFT))
        right_h = (sum(head_h + len(groups[s]) * row_h for s in self.RIGHT if s != "Snoozed")
                   + head_h + snz_rows * row_h)
        box_bot = (box_top + pad_top + max(left_h, right_h) + add_h + wait_h + pad_bot)
        H = box_bot + status_h + dp(4)
        self.h = H
        box = (side, box_top, W - side, box_bot)

        c.delete("all")
        self._rows.clear()
        self._row_y.clear()
        self._sec_bounds = []
        self._sec_rows = {}
        self._click.clear()
        self._entry = None
        c.configure(width=W, height=H)
        chrome = self._photo(("chrome", W, H),
                             lambda: art.flatten(art.panel(W, H, th, self.scale, title_h, box,
                                                           status_h - dp(4)), (255, 0, 255)))
        c.create_image(0, 0, image=chrome, anchor="nw")

        self._draw_head(W, title_h, tasks, done, cfg)
        a0, a1 = th["accent"]

        # Two columns of sections
        lx0 = side + dp(4)
        rx1 = W - side - dp(4)
        cols = self._cols = [(lx0, lx0 + colw), (rx1 - colw, rx1)]
        self._list_x = (lx0, rx1)
        self._sec_col = {s: 0 for s in self.LEFT}
        self._sec_col.update({s: 1 for s in self.RIGHT})
        x0, x1 = cols[0]
        y = box_top + pad_top
        y = self._draw_today(sg, x0, x1, y, head_h, row_h)
        y = self._draw_asks(ak, x0, x1, y, head_h, row_h)
        col_y = [y, box_top + pad_top]
        for sec in task_data.SECTION_ORDER:
            ci = self._sec_col.get(sec, 0)
            x0, x1 = cols[ci]
            y = col_y[ci]
            rows = groups[sec]
            sec_top = y
            col = art.SECTION_COLORS[sec]
            label = f"{sec}  {len(rows)}"
            cw_, ch_ = self.f_chip.measure(label) + dp(18), dp(19)
            cy = y + head_h // 2 + dp(2)
            chip = self._photo(("chip", sec, cw_, ch_),
                               lambda: art.gel(cw_, ch_, art._lighter(col, 0.35), col))
            c.create_image(x0 + dp(4), cy, image=chip, anchor="w")
            c.create_text(x0 + dp(4) + cw_ // 2, cy, text=label, fill=CHIP_INK, font=self.f_chip)
            lx = x0 + dp(4) + cw_ + dp(8)
            if x1 - dp(8) > lx:
                lw = x1 - dp(8) - lx
                line = self._photo(("fade", sec, lw), lambda: _fade_line(lw, max(1, dp(1)), col))
                c.create_image(lx, cy, image=line, anchor="w")
            y += head_h
            for t in rows:
                self._row(t, x0, y, x1, row_h, done)
                self._sec_rows.setdefault(sec, []).append((t, y))
                y += row_h
            self._sec_bounds.append((sec, sec_top, y))
            col_y[ci] = y

        # Snoozed (right column): folded away by default, opens on click, and
        # is a drop target (drop = snooze for 2 weeks; drag out = wake).
        x0, x1 = cols[1]
        y = col_y[1]
        sec_top = y
        self._header("Snoozed", len(snoozed), x0, x1, y, head_h,
                     toggle=self._toggle_snoozed, opened=self._open_snoozed)
        y += head_h
        if self._open_snoozed:
            for t in snoozed:
                self._row(t, x0, y, x1, row_h, done, snoozed=True)
                self._sec_rows.setdefault("Snoozed", []).append((t, y))
                y += row_h
        self._sec_bounds.append(("Snoozed", sec_top, y))
        col_y[1] = y

        # Bottom row spans both columns
        x0, x1 = cols[0][0], cols[1][1]
        y = max(col_y)

        # Quick add
        ay = y + dp(8)
        ih = dp(26)
        bw = dp(54)
        iw = (x1 - x0) - bw - dp(8)
        frame = self._photo(("input", iw, ih, 0), lambda: art.input_frame(iw, ih, th, dp(8)))
        frame_hot = self._photo(("input", iw, ih, 1), lambda: art.input_frame(iw, ih, th, dp(8), True))
        c.create_image(x0, ay, image=frame, anchor="nw", tags=("entry_ui", "entry_bg"))
        entry = tk.Entry(c, font=self.f_body, relief="flat", bd=0, bg=_hex(th["input"]),
                         fg=th["dim"], insertbackground=th["text"], highlightthickness=0,
                         insertwidth=max(1, dp(1)), disabledbackground=_hex(th["input"]))
        c.create_window(x0 + dp(10), ay + ih // 2, window=entry, anchor="w",
                        width=iw - dp(18), height=ih - dp(8), tags=("entry_ui",))
        self._entry = entry
        placeholder = "Add a task"
        entry.insert(0, placeholder)
        entry._placeholder = True

        def focus_in(_e):
            c.itemconfigure("entry_bg", image=frame_hot)
            if entry._placeholder:
                entry.delete(0, "end")
                entry.configure(fg=th["text"])
                entry._placeholder = False

        def focus_out(_e):
            c.itemconfigure("entry_bg", image=frame)
            if not entry.get():
                entry.insert(0, placeholder)
                entry.configure(fg=th["dim"])
                entry._placeholder = True
        entry.bind("<FocusIn>", focus_in)
        entry.bind("<FocusOut>", focus_out)
        entry.bind("<Return>", self._add)
        # overrideredirect windows don't take keyboard focus on their own.
        entry.bind("<Button-1>", lambda e: (self.win.focus_force(), entry.focus_set()))
        entry.bind("<Escape>", lambda e: self.on_close())

        def add_click():
            self._add()
        bx = x1 - bw
        b_off = self._photo(("addbtn", bw, ih, 0), lambda: art.gel(bw, ih, a0, a1))
        b_on = self._photo(("addbtn", bw, ih, 1),
                           lambda: art.gel(bw, ih, art._lighter(a0, 0.3), art._lighter(a1, 0.2)))
        c.create_image(bx, ay, image=b_off, anchor="nw", tags=("b_add", "b_add_bg", "entry_ui"))
        c.create_text(bx + bw // 2, ay + ih // 2, text="Add", fill=CHIP_INK, font=self.f_chip,
                      tags=("b_add", "entry_ui"))
        self._hover("b_add", b_on, b_off)
        self._click["b_add"] = add_click
        self._done_zone = (ay - dp(2), ay + ih + dp(2))

        if self._open_waiting:
            wy = y + add_h
            self._header("Waiting", len(queue), x0, x1, wy, head_h, color=art.WAIT_COLOR,
                         toggle=self._toggle_waiting, opened=True)
            wy += head_h
            for qe in queue:
                self._wait_row(qe, x0, wy, x1, row_h)
                wy += row_h

        self._draw_status(W, side, box_bot, status_h, pending, fetched)
        self.host._update_usage_position()
        self.host.root.after(10, self._rehover)
        if self._view_id:
            c.after_idle(lambda: self._show_view(self._view_id, animate=False))

    # ---------- shared header + status line ----------

    def _draw_head(self, W, title_h, tasks, done, cfg):
        dp, c, th = self.dp, self.canvas, self.th
        # Title: the crow (click to change theme), name, count
        ty = title_h // 2 + dp(1)
        icon = self._photo(("crow", dp(30)), lambda: art.crow_icon(dp(30)) or Image.new("RGBA", (1, 1)))
        c.create_image(dp(14), ty, image=icon, anchor="w", tags=("crow",))
        self._click["crow"] = self._cycle_theme
        c.tag_bind("crow", "<Enter>", lambda e: c.configure(cursor="hand2"))
        c.tag_bind("crow", "<Leave>", lambda e: c.configure(cursor=""))
        tx = dp(14) + icon.width() + dp(8)
        c.create_text(tx, ty, text="Tasks", anchor="w", fill=th["text"], font=self.f_title)
        open_n = sum(1 for t in tasks if not self._checked.get(t["id"]) and t["status"] != done)
        c.create_text(tx + self.f_title.measure("Tasks") + dp(8), ty + dp(1), text=f"{open_n} open",
                      anchor="w", fill=th["dim"], font=self.f_small)

        # Focus / Board tabs
        ox_tabs = tx + self.f_title.measure("Tasks") + dp(8) + self.f_small.measure(f"{open_n} open") + dp(14)
        th_h = dp(22)
        names = (("focus", "Focus"), ("board", "Board"))
        tws = [self.f_small.measure(n) + dp(20) for _, n in names]
        frame = self._photo(("tabs", sum(tws) + dp(4), th_h + dp(4)),
                            lambda: art.input_frame(sum(tws) + dp(4), th_h + dp(4), th, dp(8)))
        c.create_image(ox_tabs - dp(2), ty - th_h // 2 - dp(2), image=frame, anchor="nw")
        a0, a1 = th["accent"]
        xx = ox_tabs
        for (key, name), tw_ in zip(names, tws):
            tag = "tab_" + key
            on_tab = self.view == key
            if on_tab:
                img = self._photo(("tabon", tw_, th_h), lambda tw_=tw_: art.gel(tw_, th_h, a0, a1))
            else:
                img = self._blank(tw_, th_h)
            c.create_image(xx, ty - th_h // 2, image=img, anchor="nw", tags=(tag,))
            c.create_text(xx + tw_ // 2, ty, text=name, font=self.f_small,
                          fill=CHIP_INK if on_tab else th["dim"], tags=(tag, tag + "_t"))
            self._click[tag] = lambda key=key: self._set_view(key)
            if not on_tab:
                c.tag_bind(tag, "<Enter>", lambda e, tg=tag: (c.itemconfigure(tg + "_t", fill=th["text"]),
                                                             c.configure(cursor="hand2")))
                c.tag_bind(tag, "<Leave>", lambda e, tg=tag: (c.itemconfigure(tg + "_t", fill=th["dim"]),
                                                             c.configure(cursor="")))
            xx += tw_

        # Close orb + Notion pill
        od = dp(22)
        ox = W - dp(14) - od
        o0, o1 = th["orb"]
        off = self._photo(("orb", od, 0), lambda: art.orb(od, o0, o1, "x"))
        on = self._photo(("orb", od, 1), lambda: art.orb(od, o0, o1, "x", hot=True))
        c.create_image(ox, ty - od // 2, image=off, anchor="nw", tags=("close", "close_bg"))
        self._hover("close", on, off)
        self._click["close"] = self.on_close

        nw_, nh = self.f_small.measure("Notion") + dp(22), dp(22)
        nx = ox - dp(8) - nw_
        glass_top = tuple(min(255, v + 40) for v in th["top"])
        n_off = self._photo(("npill", nw_, nh, 0),
                            lambda: art.gel(nw_, nh, glass_top, th["bot"], alpha=200))
        a0, a1 = th["accent"]
        n_on = self._photo(("npill", nw_, nh, 1), lambda: art.gel(nw_, nh, a0, a1))
        c.create_image(nx, ty - nh // 2, image=n_off, anchor="nw", tags=("b_notion", "b_notion_bg"))
        c.create_text(nx + nw_ // 2, ty, text="Notion", fill=th["text"], font=self.f_small,
                      tags=("b_notion", "b_notion_txt"))
        c.tag_bind("b_notion", "<Enter>", lambda e: (c.itemconfigure("b_notion_bg", image=n_on),
                                                    c.itemconfigure("b_notion_txt", fill=CHIP_INK),
                                                    c.configure(cursor="hand2")))
        c.tag_bind("b_notion", "<Leave>", lambda e: (c.itemconfigure("b_notion_bg", image=n_off),
                                                    c.itemconfigure("b_notion_txt", fill=th["text"]),
                                                    c.configure(cursor="")))
        self._click["b_notion"] = lambda: self._open(cfg.get("notion_url"))

        # "Check now": the morning check-in, on demand
        lab = "Checking…" if getattr(self, "_check_busy", False) else "Check now"
        kw = self.f_small.measure("Check now") + dp(22)
        kx = nx - dp(6) - kw
        k_off = self._photo(("kpill", kw, nh, 0),
                            lambda: art.gel(kw, nh, glass_top, th["bot"], alpha=200))
        k_on = self._photo(("kpill", kw, nh, 1), lambda: art.gel(kw, nh, a0, a1))
        c.create_image(kx, ty - nh // 2, image=k_off, anchor="nw", tags=("b_check", "b_check_bg"))
        c.create_text(kx + kw // 2, ty, text=lab, fill=th["text"], font=self.f_small,
                      tags=("b_check", "b_check_txt"))
        c.tag_bind("b_check", "<Enter>", lambda e: (c.itemconfigure("b_check_bg", image=k_on),
                                                   c.itemconfigure("b_check_txt", fill=CHIP_INK),
                                                   c.configure(cursor="hand2")))
        c.tag_bind("b_check", "<Leave>", lambda e: (c.itemconfigure("b_check_bg", image=k_off),
                                                   c.itemconfigure("b_check_txt", fill=th["text"]),
                                                   c.configure(cursor="")))
        self._click["b_check"] = self._check_now


    def _draw_status(self, W, side, box_bot, status_h, pending, fetched):
        dp, c, th = self.dp, self.canvas, self.th
        # Status line, floating on the potion. "N waiting" opens the list.
        sy = box_bot + status_h // 2 + dp(6)
        sx = side + dp(10)
        if self.store.syncing:
            msg = "Syncing…"
        elif pending and not task_data.has_token():
            msg = f"{pending} waiting for the daily sync"
        elif pending and self.store.last_error:
            msg = f"{pending} not synced, will retry"
        else:
            msg = f"Synced {_ago(fetched)}"
        c.create_text(sx, sy, text=msg, anchor="w", fill=th["text"], font=self.f_small,
                      tags=("st_wait",))
        if pending:
            mw = self.f_small.measure(msg)
            self._chevron(sx + mw + dp(10), sy, self._open_waiting, th["text"], ("st_wait",))
            hit = self._blank(mw + dp(22), dp(22))
            c.create_image(sx - dp(2), sy - dp(11), image=hit, anchor="nw", tags=("st_wait",))
            self._click["st_wait"] = self._toggle_waiting
            c.tag_bind("st_wait", "<Enter>", lambda e: c.configure(cursor="hand2"))
            c.tag_bind("st_wait", "<Leave>", lambda e: c.configure(cursor=""))
        ld = self._last_done
        if ld and time.time() - ld["at"] < 10:
            uw, uh = self.f_chip.measure("Undo") + dp(22), dp(22)
            ux = W - side - dp(10) - uw
            a0, a1 = th["accent"]
            u_off = self._photo(("undo", uw, uh, 0), lambda: art.gel(uw, uh, a0, a1))
            u_on = self._photo(("undo", uw, uh, 1),
                               lambda: art.gel(uw, uh, art._lighter(a0, 0.3), art._lighter(a1, 0.2)))
            c.create_image(ux, sy - uh // 2, image=u_off, anchor="nw", tags=("b_undo", "b_undo_bg"))
            c.create_text(ux + uw // 2, sy, text="Undo", fill=CHIP_INK, font=self.f_chip, tags=("b_undo",))
            self._hover("b_undo", u_on, u_off)
            self._click["b_undo"] = self._undo_done
            label = "Done: " + self._fit(ld["t"].get("title") or "Task", self.f_small, dp(200))
            c.create_text(ux - dp(10), sy, text=label, anchor="e", fill=th["text"], font=self.f_small)

    # ---------- Focus view: In motion / Up next / Inbox ----------

    @property
    def view(self):
        v = task_data.config().get("view", "focus")
        return v if v in ("focus", "board") else "focus"

    def _set_view(self, v):
        if v == self.view:
            return
        cfg = task_data.config()
        cfg["view"] = v
        task_data._write(task_data.CONFIG_FILE, cfg)
        self._hide_view()
        self._hide_pop()
        self._ask_open = None
        self.render()

    def _card(self, w, h, fill, edge, r=None, dashed=False):
        """Rounded card: opaque fill + 1px edge (RGBA), drawn 2x then scaled."""
        from PIL import ImageDraw
        S = 2
        r = self.dp(10) if r is None else r
        img = Image.new("RGBA", (w * S, h * S), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([0, 0, w * S - 1, h * S - 1], radius=r * S, fill=fill, outline=None)
        if dashed:
            # dashes along a rounded rect: draw the outline, then punch gaps
            ol = Image.new("RGBA", img.size, (0, 0, 0, 0))
            ImageDraw.Draw(ol).rounded_rectangle([0, 0, w * S - 1, h * S - 1], radius=r * S,
                                                 outline=edge, width=S)
            a = np.array(ol)
            step = 6 * S
            yy, xx = np.mgrid[0:h * S, 0:w * S]
            a[..., 3] = a[..., 3] * (((xx // step + yy // step) % 2) == 0)
            img.alpha_composite(Image.fromarray(a))
        else:
            d.rounded_rectangle([0, 0, w * S - 1, h * S - 1], radius=r * S, outline=edge, width=S)
        return img.resize((w, h), Image.LANCZOS)

    def _card_photo(self, key, w, h, fill, edge, r=None, dashed=False):
        return self._photo(("card",) + tuple(key) + (w, h),
                           lambda: self._card(w, h, fill, edge, r, dashed))

    def _glyph(self, x, y, code, color, tags=(), size=None):
        if not hasattr(self, "f_icon"):
            fam = "Segoe Fluent Icons" if "Segoe Fluent Icons" in tkfont.families() else "Segoe MDL2 Assets"
            self.f_icon = tkfont.Font(family=fam, size=9)
        return self.canvas.create_text(x, y, text=code, font=self.f_icon, fill=color, anchor="center",
                                       tags=tags)

    def _link(self, x, y, text, fn, tag, color, anchor="w"):
        """Text link with an arrow; returns its width."""
        c, dp = self.canvas, self.dp
        w = self.f_chip.measure(text)
        x0 = x if anchor == "w" else x - w - dp(16)
        c.create_image(x0 - dp(4), y - dp(10), image=self._blank(w + dp(22), dp(20)), anchor="nw",
                       tags=(tag,))
        c.create_text(x0, y, text=text, anchor="w", fill=color, font=self.f_chip, tags=(tag, tag + "_t"))
        self._glyph(x0 + w + dp(9), y + dp(1), "\uE72A", color, tags=(tag, tag + "_t"))
        self._click[tag] = fn
        c.tag_bind(tag, "<Enter>", lambda e: c.configure(cursor="hand2"))
        c.tag_bind(tag, "<Leave>", lambda e: c.configure(cursor=""))
        return w + dp(16)

    def _focus_data(self, tasks, snoozed):
        done = task_data.config().get("done_status", task_data.DEFAULT_DONE)
        live = [t for t in tasks if t["status"] != done and not self._checked.get(t["id"])]
        motion = task_data.apply_order("Designing", [t for t in live if t["status"] in
                                                     ("In Design", "In progress")])
        todo = task_data.apply_order("To do", [t for t in live if t["status"] == "Not started"])
        sg = self._suggestions() or {}
        sg_by = {it.get("task_id"): it for it in sg.get("items", []) if it.get("task_id")}
        # Up next keeps your order; the daily picks only rank cards you never placed
        placed = set(task_data.load_order().get("To do", []))
        rank = {it.get("task_id"): i for i, it in enumerate(sg.get("items", []))}
        todo = ([t for t in todo if t["id"] in placed] +
                sorted((t for t in todo if t["id"] not in placed), key=lambda t: rank.get(t["id"], 99)))
        waiting = {"Testing": [t for t in live if task_data.section_of(t["status"]) == "Testing"],
                   "With dev": [t for t in live if task_data.section_of(t["status"]) == "With dev"]}
        return motion, todo, waiting, sg_by

    def _next_action(self, t, sg_by):
        it = sg_by.get(t["id"])
        if it and it.get("steps"):
            return it["steps"][0]
        d = (t.get("desc") or "").strip()
        if d:
            return re.split(r"(?<=[.?!])\s|\n", d)[0]
        return "No next step yet"

    def _sub_line(self, t, sg_by):
        it = sg_by.get(t["id"])
        if it and it.get("why"):
            return it["why"]
        d = (t.get("desc") or "").strip()
        if d:
            return d.splitlines()[0]
        return ("Added " + _short_date(t["started"])) if t.get("started") else ""

    def _render_focus(self, tasks, fetched, queue, snoozed, cfg, done):
        dp, c, th = self.dp, self.canvas, self.th
        W = dp(self.W)
        title_h, side, status_h = dp(46), dp(10), dp(38)
        motion, todo, waiting, sg_by = self._focus_data(tasks, snoozed)
        ak = self._asks()
        asks = (ak or {}).get("items") or []

        inner_x0, inner_x1 = side + dp(12), W - side - dp(12)
        inner = inner_x1 - inner_x0
        gap = dp(8)
        sec_h = dp(30)
        slot_w = (inner - 2 * gap) // 3
        slot_h = dp(164)
        left_w = (inner - dp(14)) * 61 // 100
        right_w = inner - dp(14) - left_w
        top_h, row_h2 = dp(62), dp(46)
        MAXUP = 5
        up_rows = todo[:MAXUP]
        up_h = sec_h + (top_h + dp(6) if up_rows else dp(40)) + max(0, len(up_rows) - 1) * (row_h2 + dp(6)) \
            + (dp(24) if len(todo) > MAXUP else 0)
        inbox_items = [("ask", it) for it in asks[:6]]
        for k in ("Testing", "With dev"):
            if waiting[k]:
                inbox_items.append(("wait", k))
        ib_row = dp(46)
        in_h = sec_h + (len(inbox_items) * ib_row + dp(8) if inbox_items else dp(40))

        box_top = title_h
        box_bot = box_top + dp(12) + sec_h + slot_h + dp(18) + max(up_h, in_h) + dp(10)
        H = box_bot + status_h + dp(4)
        self.h = H
        box = (side, box_top, W - side, box_bot)

        c.delete("all")
        self._rows.clear()
        self._row_y.clear()
        self._sec_bounds = []
        self._sec_rows = {}
        self._click.clear()
        self._entry = None
        self._done_zone = None
        self._ask_rows = {}
        self._fdrag = {}          # tag -> (task, "slot" | "up")
        self._fslots = []         # [(x0, y0, x1, y1)]
        self._fmotion_ids = [t["id"] for t in motion]
        self._fmotion_tasks = list(motion)
        self._sec_col = {"Designing": 1, "To do": 0, "Testing": 1, "With dev": 1}
        c.configure(width=W, height=H)
        chrome = self._photo(("chrome", W, H),
                             lambda: art.flatten(art.panel(W, H, th, self.scale, title_h, box,
                                                           status_h - dp(4)), (255, 0, 255)))
        c.create_image(0, 0, image=chrome, anchor="nw")
        self._draw_head(W, title_h, tasks, done, cfg)

        a0, a1 = th["accent"]
        acc = _hex(a1)
        fill = tuple(min(255, v + 10) for v in th["input"]) + (255,)
        fill_hi = tuple(min(255, v + 22) for v in th["input"]) + (255,)
        edge = tuple(min(255, v + 46) for v in th["input"]) + (255,)
        focus_fill = tuple(int(f * 0.8 + a * 0.2) for f, a in zip(th["input"], a1)) + (255,)
        lh_s = self.f_small.metrics("linespace") + dp(1)
        lh_b = self.f_sem.metrics("linespace") + dp(1)

        def section(x, y, name, count=None):
            c.create_text(x, y + sec_h // 2, text=name, anchor="w", fill=th["text"], font=self.f_head)
            if count:
                cx = x + self.f_head.measure(name) + dp(8)
                bw = self.f_small.measure(str(count)) + dp(12)
                img = self._card_photo(("badge",), bw, dp(18), fill_hi, edge, r=dp(5))
                c.create_image(cx, y + sec_h // 2, image=img, anchor="w")
                c.create_text(cx + bw // 2, y + sec_h // 2, text=str(count), fill=th["dim"], font=self.f_small)

        def hover_swap(tag, on, off):
            c.tag_bind(tag, "<Enter>", lambda e: (c.itemconfigure(tag + "_bg", image=on),
                                                  c.configure(cursor="hand2")))
            c.tag_bind(tag, "<Leave>", lambda e: (c.itemconfigure(tag + "_bg", image=off),
                                                  c.configure(cursor="")))

        # ---- In motion: three slots ----
        y = box_top + dp(12)
        section(inner_x0, y, "In motion")
        used = min(3, len(motion))
        lab = f"{used} / 3 slots"
        rx = inner_x1
        c.create_text(rx, y + sec_h // 2, text=lab, anchor="e", fill=th["dim"], font=self.f_small)
        dx = rx - self.f_small.measure(lab) - dp(10)
        for i in range(3):
            pw_ = dp(14)
            img = self._card_photo(("pip", i < used), pw_, dp(6),
                                   (a1 + (255,)) if i < used else fill_hi, (0, 0, 0, 0), r=dp(3))
            c.create_image(dx - (2 - i) * (pw_ + dp(3)), y + sec_h // 2, image=img, anchor="e")
        if len(motion) > 3:
            c.create_text(inner_x0 + self.f_head.measure("In motion") + dp(10), y + sec_h // 2,
                          text=f"+{len(motion) - 3} more on Board", anchor="w", fill=th["dim"],
                          font=self.f_small)
        y += sec_h
        sy = y
        for i in range(3):
            sx = inner_x0 + i * (slot_w + gap)
            tag = f"slot_{i}"
            pad = dp(10)
            self._fslots.append((sx, sy, sx + slot_w, sy + slot_h))
            if i < len(motion):
                t = motion[i]
                focus = i == 0
                off = self._card_photo(("slot", focus, 0), slot_w, slot_h,
                                       focus_fill if focus else fill, (a1 + (255,)) if focus else edge)
                on = self._card_photo(("slot", focus, 1), slot_w, slot_h,
                                      focus_fill if focus else fill_hi, (a1 + (255,)) if focus else edge)
                c.create_image(sx, sy, image=off, anchor="nw", tags=(tag, tag + "_bg"))
                hover_swap(tag, on, off)
                self._click[tag] = lambda t=t: self._toggle_view(t)
                self._fdrag[tag] = (t, "slot")
                self._sec_rows.setdefault("Designing", []).append((t, sy))
                yy = sy + pad
                c.create_text(sx + pad, yy + dp(9), text=f"SLOT 0{i + 1}", anchor="w", fill=th["dim"],
                              font=self.f_tiny, tags=(tag,))
                chip = "Your focus" if focus else ("In progress" if t["status"] == "In progress" else "Designing")
                cw_ = self.f_tiny.measure(chip) + dp(14)
                cimg = self._card_photo(("chip", focus), cw_, dp(18),
                                        (a1 + (255,)) if focus else fill_hi, (0, 0, 0, 0), r=dp(9))
                c.create_image(sx + slot_w - pad, yy + dp(9), image=cimg, anchor="e", tags=(tag,))
                c.create_text(sx + slot_w - pad - cw_ // 2, yy + dp(9), text=chip,
                              fill=CHIP_INK if focus else th["text"], font=self.f_tiny, tags=(tag,))
                yy += dp(26)
                for ln in self._wrap(t.get("title") or "Untitled", self.f_sem, slot_w - 2 * pad)[:2]:
                    c.create_text(sx + pad, yy, text=ln, anchor="nw", fill=th["text"], font=self.f_sem,
                                  tags=(tag,))
                    yy += lh_b
                # Next action box
                nb_y = sy + dp(80)
                nb_h = dp(52)
                nimg = self._card_photo(("next", focus), slot_w - 2 * pad, nb_h,
                                        tuple(max(0, v - 8) for v in (focus_fill if focus else fill)[:3]) + (255,),
                                        (0, 0, 0, 0), r=dp(6))
                c.create_image(sx + pad, nb_y, image=nimg, anchor="nw", tags=(tag,))
                c.create_text(sx + pad + dp(7), nb_y + dp(5), text="NEXT", anchor="nw", fill=th["dim"],
                              font=self.f_tiny, tags=(tag,))
                nl = self._wrap(self._next_action(t, sg_by), self.f_small, slot_w - 2 * pad - dp(14))
                if len(nl) > 1:
                    nl = [nl[0], self._fit(" ".join(nl[1:]), self.f_small, slot_w - 2 * pad - dp(14))]
                ny = nb_y + dp(5) + self.f_tiny.metrics("linespace")
                for ln in nl[:2]:
                    c.create_text(sx + pad + dp(7), ny, text=ln, anchor="nw", fill=th["text"],
                                  font=self.f_small, tags=(tag,))
                    ny += lh_s
                # links
                ly = sy + slot_h - pad - dp(6)
                self._link(sx + pad, ly, "Open chat", lambda t=t: self._open_chat(t), f"slot_o{i}",
                           acc if focus else th["text"])
                dtag = f"slot_d{i}"
                dw = self.f_small.measure("Done") + dp(22)
                dimg = self._card_photo(("done_b",), dw, dp(20), fill_hi, edge, r=dp(6))
                c.create_image(sx + slot_w - pad, ly, image=dimg, anchor="e", tags=(dtag,))
                self._glyph(sx + slot_w - pad - dw + dp(10), ly, "\uE73E", th["dim"], tags=(dtag,))
                c.create_text(sx + slot_w - pad - dp(7), ly, text="Done", anchor="e", fill=th["text"],
                              font=self.f_small, tags=(dtag,))
                self._click[dtag] = lambda t=t: self._finish(t)
                c.tag_bind(dtag, "<Enter>", lambda e: c.configure(cursor="hand2"))
                c.tag_bind(dtag, "<Leave>", lambda e: c.configure(cursor=""))
            else:
                img = self._card_photo(("empty",), slot_w, slot_h, (0, 0, 0, 0), edge, dashed=True)
                c.create_image(sx, sy, image=img, anchor="nw", tags=(tag,))
                c.create_text(sx + pad, sy + pad + dp(9), text=f"SLOT 0{i + 1}", anchor="w",
                              fill=th["dim"], font=self.f_tiny)
                c.create_text(sx + slot_w // 2, sy + slot_h // 2 - dp(8), text="Free slot",
                              fill=th["dim"], font=self.f_small)
                if todo and i == len(motion):
                    t = todo[0]
                    nm = "Start next"
                    lw = self.f_chip.measure(nm) + dp(16)
                    self._link(sx + (slot_w - lw) // 2, sy + slot_h // 2 + dp(12), nm,
                               lambda t=t: self._move_to_section(t, "Designing"), f"slot_s{i}", acc)

        # ---- Up next ----
        y = sy + slot_h + dp(18)
        lx0, lx1 = inner_x0, inner_x0 + left_w
        section(lx0, y, "Up next", len(todo) or None)
        aw = self._link(lx1, y + sec_h // 2, "Add task", lambda: self._add(), "up_add", th["dim"], anchor="e")
        ry = y + sec_h
        if not up_rows:
            c.create_text(lx0, ry + dp(14), text="Nothing queued", anchor="w", fill=th["dim"], font=self.f_small)
        for i, t in enumerate(up_rows):
            top = i == 0
            rh = top_h if top else row_h2
            tag = f"up_{i}"
            rw = lx1 - lx0
            if top:
                off = self._card_photo(("uptop", 0), rw, rh, focus_fill, a1 + (255,))
                on = self._card_photo(("uptop", 1), rw, rh, focus_fill, a1 + (255,))
            else:
                off = self._card_photo(("uprow", 0), rw, rh, fill, edge)
                on = self._card_photo(("uprow", 1), rw, rh, fill_hi, edge)
            c.create_image(lx0, ry, image=off, anchor="nw", tags=(tag, tag + "_bg"))
            hover_swap(tag, on, off)
            self._click[tag] = lambda t=t: self._toggle_view(t)
            self._fdrag[tag] = (t, "up")
            self._sec_rows.setdefault("To do", []).append((t, ry))
            # number badge
            bs = dp(26)
            bimg = self._card_photo(("num", top), bs, bs, (a1 + (255,)) if top else fill_hi, (0, 0, 0, 0),
                                    r=dp(6))
            c.create_image(lx0 + dp(10), ry + rh // 2, image=bimg, anchor="w", tags=(tag,))
            c.create_text(lx0 + dp(10) + bs // 2, ry + rh // 2, text=f"0{i + 1}" if i < 9 else str(i + 1),
                          fill=CHIP_INK if top else th["dim"], font=self.f_chip, tags=(tag,))
            tx_ = lx0 + dp(10) + bs + dp(10)
            btn_w = (self.f_chip.measure("Start") + dp(38)) if top else dp(20)
            text_w = lx1 - dp(12) - btn_w - dp(8) - tx_
            ty_ = ry + (dp(8) if top else dp(7))
            if top:
                c.create_text(tx_, ty_, text="TOP PRIORITY", anchor="nw", fill=acc, font=self.f_tiny,
                              tags=(tag,))
                ty_ += self.f_tiny.metrics("linespace") + dp(1)
            c.create_text(tx_, ty_, text=self._fit(t.get("title") or "Untitled", self.f_sem, text_w),
                          anchor="nw", fill=th["text"], font=self.f_sem, tags=(tag,))
            ty_ += lh_b
            sub = self._sub_line(t, sg_by)
            if sub:
                c.create_text(tx_, ty_, text=self._fit(sub, self.f_small, text_w), anchor="nw",
                              fill=th["dim"], font=self.f_small, tags=(tag,))
            if top:
                stag = "up_start"
                bw, bh = btn_w, dp(26)
                b_off = self._photo(("startbtn", bw, bh, 0), lambda: art.gel(bw, bh, a0, a1))
                b_on = self._photo(("startbtn", bw, bh, 1),
                                   lambda: art.gel(bw, bh, art._lighter(a0, 0.3), art._lighter(a1, 0.2)))
                bx = lx1 - dp(12) - bw
                c.create_image(bx, ry + rh // 2 - bh // 2, image=b_off, anchor="nw",
                               tags=(stag, stag + "_bg"))
                c.create_text(bx + dp(12), ry + rh // 2, text="Start", anchor="w", fill=CHIP_INK,
                              font=self.f_chip, tags=(stag,))
                self._glyph(bx + bw - dp(14), ry + rh // 2 + dp(1), "\uE72A", CHIP_INK, tags=(stag,))
                self._hover(stag, b_on, b_off)
                self._click[stag] = lambda t=t: self._move_to_section(t, "Designing")
            else:
                self._glyph(lx1 - dp(18), ry + rh // 2, "\uE76C", th["dim"], tags=(tag,))
            ry += rh + dp(6)
        if len(todo) > MAXUP:
            self._link(lx0 + dp(2), ry + dp(8), f"{len(todo) - MAXUP} more on Board",
                       lambda: self._set_view("board"), "up_more", th["dim"])

        # ---- Inbox ----
        self._fup = (lx0, y, lx1, max(ry, y + sec_h + dp(40)))
        rx0, rx1 = lx1 + dp(14), inner_x1
        section(rx0, y, "Inbox", len(inbox_items) or None)
        if ak is not None:
            if self._ask_busy:
                c.create_text(rx1, y + sec_h // 2, text="Checking…", anchor="e", fill=th["dim"],
                              font=self.f_small)
            else:
                self._refresh_btn("ask_ref", rx1 + dp(4), y + sec_h // 2, lambda: self._refresh_asks(force=True))
        iy = y + sec_h
        if not inbox_items:
            c.create_text(rx0, iy + dp(14), text="All clear", anchor="w", fill=th["dim"], font=self.f_small)
        else:
            ch = len(inbox_items) * ib_row + dp(8)
            img = self._card_photo(("inbox",), rx1 - rx0, ch, fill, edge)
            c.create_image(rx0, iy, image=img, anchor="nw")
            yy = iy + dp(4)
            for j, (kind, it) in enumerate(inbox_items):
                tag = f"ib_{j}"
                c.create_image(rx0 + dp(2), yy, image=self._blank(rx1 - rx0 - dp(4), ib_row), anchor="nw",
                               tags=(tag,))
                ic = dp(26)
                iimg = self._card_photo(("ibic", kind), ic, ic, fill_hi, (0, 0, 0, 0), r=dp(6))
                c.create_image(rx0 + dp(10), yy + ib_row // 2, image=iimg, anchor="w", tags=(tag,))
                tw2 = rx1 - rx0 - dp(10) - ic - dp(10) - dp(10)
                tx2 = rx0 + dp(10) + ic + dp(10)
                if kind == "ask":
                    self._glyph(rx0 + dp(10) + ic // 2, yy + ib_row // 2, "\uE8BD", _hex(self.ASK_COLOR),
                                tags=(tag,))
                    who = it.get("from") or "Someone"
                    c.create_text(tx2, yy + dp(7), text=self._fit(who, self.f_sem, tw2), anchor="nw",
                                  fill=th["text"], font=self.f_sem, tags=(tag,))
                    c.create_text(tx2, yy + dp(7) + lh_b, text=self._fit(it.get("text", ""), self.f_small, tw2),
                                  anchor="nw", fill=th["dim"], font=self.f_small, tags=(tag,))
                    self._ask_rows[it["id"]] = (it, rx0, yy, rx1, ib_row)
                    self._click[tag] = lambda it=it: self._toggle_ask(it)
                    c.tag_bind(tag, "<Enter>", lambda e, it=it: self._hover_ask(it))
                    c.tag_bind(tag, "<Leave>", lambda e: self._unhover_ask())
                else:
                    n = len(waiting[it])
                    self._glyph(rx0 + dp(10) + ic // 2, yy + ib_row // 2,
                                "\uE823", th["dim"], tags=(tag,))
                    c.create_text(tx2, yy + dp(7), text=it, anchor="nw", fill=th["text"], font=self.f_sem,
                                  tags=(tag,))
                    c.create_text(tx2, yy + dp(7) + lh_b, text=f"{n} card{'s' if n != 1 else ''} waiting",
                                  anchor="nw", fill=th["dim"], font=self.f_small, tags=(tag,))
                    self._click[tag] = lambda: self._set_view("board")
                    c.tag_bind(tag, "<Enter>", lambda e: c.configure(cursor="hand2"))
                    c.tag_bind(tag, "<Leave>", lambda e: c.configure(cursor=""))
                if j < len(inbox_items) - 1:
                    c.create_line(tx2, yy + ib_row, rx1 - dp(10), yy + ib_row, fill=_hex(edge[:3]))
                yy += ib_row
        if self._ask_open in self._ask_rows:
            c.after_idle(lambda: self._show_pop(self._ask_open, animate=False))
        else:
            self._ask_open = None

        pending = len(queue)
        self._draw_status(W, side, box_bot, status_h, pending, fetched)
        self.host._update_usage_position()
        self.host.root.after(10, self._rehover)
        if self._view_id:
            c.after_idle(lambda: self._show_view(self._view_id, animate=False))

    # ---------- Focus drag: reorder slots, pull Up next into a slot ----------

    def _prewarm_chats(self):
        """Read the Claude session list in the background so Open chat is instant."""
        import threading

        def run():
            try:
                import claude_sessions
                claude_sessions.sessions()
            except Exception:
                pass
        threading.Thread(target=run, daemon=True).start()

    def _open_chat(self, t):
        """Jump to the Claude chat that worked on this task; if there isn't
        one, start a new chat about it."""
        import os
        try:
            import claude_sessions
            det = self._details(t["id"]) or {}
            url, _ = claude_sessions.open_url(dict(t, desc=det.get("desc") or t.get("desc") or "",
                                                   url=det.get("url") or t.get("url")))
            os.startfile(url)
        except Exception:
            self._show_view(t["id"])

    def _fpress(self, e):
        c = self.canvas
        for item in reversed(c.find_overlapping(e.x, e.y, e.x, e.y)):
            tags = c.gettags(item)
            for tag in tags:
                if tag in getattr(self, "_fdrag", {}):
                    t, kind = self._fdrag[tag]
                    self._drag = {"focus": True, "tag": tag, "t": t, "kind": kind,
                                  "x": e.x, "y": e.y, "on": False}
                    return
                if tag in self._click:
                    self._drag = None
                    self._click[tag]()
                    return
        self._drag = None

    def _ftarget(self, x, y):
        for i, (x0, y0, x1, y1) in enumerate(self._fslots):
            if x0 <= x <= x1 and y0 - self.dp(6) <= y <= y1 + self.dp(6):
                return ("slot", i)
        u = getattr(self, "_fup", None)
        if u and u[0] <= x <= u[2] and u[1] <= y <= u[3]:
            return ("up", None)
        return None

    def _fmotion(self, d, e):
        dp, c, th = self.dp, self.canvas, self.th
        if not d["on"]:
            if abs(e.x - d["x"]) < dp(5) and abs(e.y - d["y"]) < dp(5):
                return
            d["on"] = True
            self._hide_view()
            w, h = dp(210), dp(38)
            a0, a1 = th["accent"]
            fill = tuple(min(255, v + 26) for v in th["input"]) + (255,)
            img = self._card_photo(("ghost",), w, h, fill, a1 + (255,))
            d["off"] = (dp(16), h // 2)
            gx, gy = e.x - d["off"][0], e.y - d["off"][1]
            c.create_image(gx, gy, image=img, anchor="nw", tags=("fghost",))
            c.create_text(gx + dp(12), gy + h // 2,
                          text=self._fit(d["t"].get("title") or "Untitled", self.f_sem, w - dp(24)),
                          anchor="w", fill=th["text"], font=self.f_sem, tags=("fghost",))
            # dim the card being moved
            bb = c.bbox(d["tag"] + "_bg") or c.bbox(d["tag"])
            if bb:
                # leave a dashed hole where the card was
                hw, hh = bb[2] - bb[0], bb[3] - bb[1]
                edge = tuple(min(255, v + 46) for v in th["input"]) + (255,)
                hole = self._card_photo(("hole",), hw, hh, tuple(th["input"]) + (255,), edge, dashed=True)
                c.create_image(bb[0], bb[1], image=hole, anchor="nw", tags=("fdim",))
            d["lx"], d["ly"] = e.x, e.y
            c.configure(cursor="fleur")
        c.move("fghost", e.x - d["lx"], e.y - d["ly"])
        d["lx"], d["ly"] = e.x, e.y
        tgt = self._ftarget(e.x, e.y)
        if tgt != d.get("tgt"):
            d["tgt"] = tgt
            c.delete("fhl")
            box = None
            if tgt and tgt[0] == "slot":
                box = self._fslots[tgt[1]]
            elif tgt and tgt[0] == "up" and d["kind"] == "slot":
                box = self._fup
            if box:
                x0, y0, x1, y1 = box
                a1 = th["accent"][1]
                img = self._card_photo(("hl",), x1 - x0 + dp(6), y1 - y0 + dp(6), (0, 0, 0, 0),
                                       a1 + (255,), r=dp(12))
                c.create_image(x0 - dp(3), y0 - dp(3), image=img, anchor="nw", tags=("fhl",))
                c.tag_lower("fhl", "fghost")
        c.tag_raise("fghost")

    def _frelease(self, d, e):
        c = self.canvas
        c.configure(cursor="")
        if not d["on"]:
            fn = self._click.get(d["tag"])
            if fn:
                fn()
            return
        c.delete("fghost", "fhl", "fdim")
        t, tgt = d["t"], self._ftarget(e.x, e.y)
        if tgt and tgt[0] == "slot":
            ids = list(self._fmotion_ids)
            i = min(tgt[1], len(ids))
            if d["kind"] == "slot":
                # swap the two slots
                j = ids.index(t["id"])
                if i < len(ids):
                    ids[i], ids[j] = ids[j], ids[i]
                task_data.save_order("Designing", ids)
            else:
                # Up next card takes the slot; the card that was there
                # goes back to Up next when all 3 slots are full
                out = ids[i] if i < len(ids) and len(ids) >= 3 else None
                if out:
                    ids[i] = t["id"]
                else:
                    ids.insert(i, t["id"])
                task_data.save_order("Designing", ids)
                if out:
                    o = next((x for x in self._fmotion_tasks if x["id"] == out), None)
                    if o:
                        self._checked.pop(o["id"], None)
                        self.store.move(o, task_data.SECTION_STATUS["To do"])
                self._move_to_section(t, "Designing")   # renders + syncs
                return
        elif tgt and tgt[0] == "up" and d["kind"] == "slot":
            self._move_to_section(t, "To do")
            return
        self.render()

    # ---------- task view popup ----------

    def _toggle_view(self, t):
        if self._view_id == t["id"]:
            self._hide_view()
        else:
            self._show_view(t["id"])

    def _hide_view(self):
        self._view_id = None
        self._view_del = None
        vw = getattr(self, "_view_win", None)
        if vw is not None:
            try:
                vw.withdraw()
            except Exception:
                pass

    def _task_by_id(self, tid):
        for rows in self._sec_rows.values():
            for t, y in rows:
                if t["id"] == tid:
                    return t, y
        return None, None

    def _details(self, tid):
        """Cached Notion details for a card: desc, assigned, images (local)."""
        import json
        p = task_data.STATE_DIR / "task_details" / f"{tid}.json"
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return None

    def _fetch_details(self, tid):
        """Pull Description, Assigned By and images from Notion (background)."""
        import json
        import threading
        import urllib.request
        if not task_data.has_token() or tid.startswith("local-"):
            return
        busy = getattr(self, "_fetching", set())
        self._fetching = busy
        if tid in busy:
            return
        busy.add(tid)

        def run():
            out = {}
            try:
                pg = self.store._req("GET", f"/pages/{tid}")
                pr = pg.get("properties", {})
                out["desc"] = "".join(x.get("plain_text", "") for x in
                                      (pr.get("Description") or {}).get("rich_text", []))
                people = {p["id"].replace("-", ""): p["name"] for p in task_data.config().get("people", [])}
                out["assigned"] = ", ".join(people.get(r["id"].replace("-", ""), "")
                                            for r in (pr.get("Assigned By") or {}).get("relation", [])).strip(", ")
                end = ((pr.get("End Date") or {}).get("date") or {}).get("start")
                out["end"] = end
                d = task_data.STATE_DIR / "task_details"
                d.mkdir(parents=True, exist_ok=True)
                imgs = []
                for i, f in enumerate((pr.get("Links or Images") or {}).get("files", [])[:6]):
                    url = (f.get("file") or f.get("external") or {}).get("url")
                    if not url:
                        continue
                    tmp = d / f"{tid}-{i}.tmp"
                    try:
                        with urllib.request.urlopen(url, timeout=20) as r:
                            tmp.write_bytes(r.read())
                        fmt = (Image.open(tmp).format or "png").lower()
                        dest = d / f"{tid}-{i}.{'jpg' if fmt == 'jpeg' else fmt}"
                        tmp.replace(dest)
                        imgs.append(str(dest))
                    except Exception:
                        tmp.unlink(missing_ok=True)
                out["images"] = imgs
                out["fetched_at"] = time.time()
                (d / f"{tid}.json").write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass
            busy.discard(tid)
            try:
                self.host.root.after(0, lambda: self._view_id == tid and self._show_view(tid, animate=False))
            except Exception:
                pass
        threading.Thread(target=run, daemon=True).start()

    def _view_thumb(self, path, s):
        from PIL import ImageDraw
        im = Image.open(path).convert("RGBA")
        w, h = im.size
        side_ = min(w, h)
        im = im.crop(((w - side_) // 2, (h - side_) // 2, (w + side_) // 2, (h + side_) // 2)).resize((s, s), Image.LANCZOS)
        mask = Image.new("L", (s * 3, s * 3), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, s * 3 - 1, s * 3 - 1], radius=self.dp(6) * 3, fill=255)
        im.putalpha(mask.resize((s, s), Image.LANCZOS).point(lambda v: 255 if v > 128 else 0))
        return im

    def _show_view(self, tid, animate=True):
        """Mini card beside the panel: title, column, dates, who asked,
        description, images, and Open in Notion / Mark done."""
        dp, th = self.dp, self.th
        t, ry = self._task_by_id(tid)
        if t is None or not self.visible:
            self._hide_view()
            return
        self._view_id = tid
        det = self._details(tid)
        if det is None or time.time() - det.get("fetched_at", 0) > 600:
            self._fetch_details(tid)
        det = det or {}
        w, pad = dp(320), dp(14)
        inner = w - 2 * pad
        title_l = self._wrap(t.get("title") or "Untitled", self.f_title, inner)
        desc = det.get("desc") or t.get("desc") or ""
        desc_l = self._wrap(desc, self.f_small, inner)[:12] if desc else []
        if not desc and det == {} and task_data.has_token():
            desc_l = ["Loading…"]
        meta = []
        sec = task_data.section_of(t.get("status"))
        if t.get("started"):
            meta.append("Started " + _short_date(t["started"]))
        if det.get("assigned"):
            meta.append("From " + det["assigned"])
        imgs = [p for p in det.get("images", []) if Path(p).exists()]
        ts = dp(64)
        lh_t = self.f_title.metrics("linespace")
        lh_s = self.f_small.metrics("linespace") + dp(2)
        rows_img = (len(imgs) + 3) // 4
        bh = dp(24)
        h = (pad + dp(20) + dp(8) + len(title_l) * lh_t + (dp(4) + lh_s if meta else 0)
             + (dp(10) + len(desc_l) * lh_s if desc_l else 0)
             + (dp(12) + rows_img * (ts + dp(6)) if imgs else 0)
             + dp(14) + bh + pad)

        # where: beside the panel, on the side of the card's column
        self.win.update_idletasks()
        px, py, pw_ = self.win.winfo_rootx(), self.win.winfo_rooty(), self.win.winfo_width()
        ci = self._sec_col.get(sec, 0)
        left_x, right_x = px - w - dp(8), px + pw_ + dp(8)
        sx = left_x if ci == 0 else right_x
        sy = py + (ry or 0) - dp(6)
        try:
            import sys as _sys
            mwa = getattr(_sys.modules.get("__main__"), "monitor_work_area", None)
            area = mwa(px + dp(20), py + (ry or 0)) if mwa else None
        except Exception:
            area = None
        if area:
            l, tp, r, b = area
            if sx < l + dp(4):
                sx = right_x
            if sx + w > r - dp(4):
                sx = left_x if left_x >= l + dp(4) else max(l + dp(4), r - w - dp(4))
            sy = max(tp + dp(4), min(sy, b - h - dp(4)))

        vw = getattr(self, "_view_win", None)
        if vw is None or not vw.winfo_exists():
            vw = self._view_win = tk.Toplevel(self.win)
            vw.overrideredirect(True)
            vw.attributes("-topmost", True)
            try:
                vw.attributes("-transparentcolor", self.key)
            except tk.TclError:
                pass
            vw.configure(bg=self.key)
            self._view_c = tk.Canvas(vw, bg=self.key, highlightthickness=0, bd=0)
            self._view_c.pack()
            vw.bind("<Escape>", lambda e: self._hide_view())
        vc = self._view_c
        vc.delete("all")
        vc.configure(width=w, height=h)
        self._view_refs = []
        col = art.SECTION_COLORS.get(sec, (170, 116, 252))
        bg = self._photo(("viewbg", w, h, sec), lambda: art.flatten(self._view_bg(w, h, col), (255, 0, 255)))
        vc.create_image(0, 0, image=bg, anchor="nw")
        y = pad
        # column chip + close
        label = sec
        cw_, ch_ = self.f_chip.measure(label) + dp(16), dp(19)
        chip = self._photo(("chip", "view", sec, cw_, ch_),
                           lambda: art.gel(cw_, ch_, art._lighter(col, 0.35), col))
        vc.create_image(pad, y, image=chip, anchor="nw")
        vc.create_text(pad + cw_ // 2, y + ch_ // 2, text=label, fill=CHIP_INK, font=self.f_chip)
        xs, xc, yc = dp(4), w - pad - dp(6), y + ch_ // 2
        for a_, b_ in (((-xs, -xs), (xs, xs)), ((-xs, xs), (xs, -xs))):
            vc.create_line(xc + a_[0], yc + a_[1], xc + b_[0], yc + b_[1], fill=th["dim"],
                           width=max(1, dp(1.5)), capstyle="round", tags=("vclose",))
        vc.create_image(xc - dp(11), yc - dp(11), image=self._blank(dp(22), dp(22)), anchor="nw",
                        tags=("vclose",))
        vc.tag_bind("vclose", "<Button-1>", lambda e: self._hide_view())
        vc.tag_bind("vclose", "<Enter>", lambda e: vc.configure(cursor="hand2"))
        vc.tag_bind("vclose", "<Leave>", lambda e: vc.configure(cursor=""))
        y += dp(20) + dp(8)
        for ln in title_l:
            vc.create_text(pad, y, text=ln, anchor="nw", fill=th["text"], font=self.f_title)
            y += lh_t
        if meta:
            y += dp(4)
            vc.create_text(pad, y, text="  ·  ".join(meta), anchor="nw", fill=th["dim"], font=self.f_small)
            y += lh_s
        if desc_l:
            y += dp(10)
            for ln in desc_l:
                vc.create_text(pad, y, text=ln, anchor="nw", fill=th["text"], font=self.f_small)
                y += lh_s
        if imgs:
            y += dp(12)
            x = pad
            for i, pth in enumerate(imgs):
                try:
                    ph = ImageTk.PhotoImage(self._view_thumb(pth, ts))
                except Exception:
                    continue
                self._view_refs.append(ph)
                tagi = f"vimg{i}"
                vc.create_image(x, y, image=ph, anchor="nw", tags=(tagi,))
                vc.tag_bind(tagi, "<Button-1>", lambda e, pth=pth: self._open_image(pth))
                vc.tag_bind(tagi, "<Enter>", lambda e: vc.configure(cursor="hand2"))
                vc.tag_bind(tagi, "<Leave>", lambda e: vc.configure(cursor=""))
                x += ts + dp(6)
                if (i + 1) % 4 == 0:
                    x = pad
                    y += ts + dp(6)
            if len(imgs) % 4:
                y += ts + dp(6)
            y -= dp(6)
        y += dp(14)
        ck = self._checked.get(tid)
        acts = [("Open in Notion", lambda: self._open(t.get("url")), False),
                ("Undo done" if ck else "Mark done", lambda: (self._toggle(t), self._hide_view()), True)]
        ax = pad
        for j, (name, fn, hot) in enumerate(acts):
            bw = self.f_small.measure(name) + dp(20)
            if hot:
                a0, a1 = th["accent"]
                img = self._photo(("vbtn", name, bw, bh), lambda bw=bw, a0=a0, a1=a1: art.gel(bw, bh, a0, a1))
            else:
                img = self._photo(("vbtn2", name, bw, bh), lambda bw=bw: art.input_frame(bw, bh, th, dp(8), True))
            tg = f"vb{j}"
            vc.create_image(ax, y, image=img, anchor="nw", tags=(tg,))
            vc.create_text(ax + bw // 2, y + bh // 2, text=name, fill=CHIP_INK if hot else th["text"],
                           font=self.f_small, tags=(tg,))
            vc.tag_bind(tg, "<Button-1>", lambda e, fn=fn: fn())
            vc.tag_bind(tg, "<Enter>", lambda e: vc.configure(cursor="hand2"))
            vc.tag_bind(tg, "<Leave>", lambda e: vc.configure(cursor=""))
            ax += bw + dp(8)
        # red Delete, right-aligned; first click asks to confirm
        self._view_del = getattr(self, "_view_del", None)
        armed = self._view_del == tid
        name = "Confirm delete" if armed else "Delete"
        bw = self.f_small.measure(name) + dp(20)
        img = self._photo(("vdel", name, bw, bh), lambda bw=bw: art.gel(bw, bh, (255, 118, 108), (214, 52, 52)))
        dx = w - pad - bw
        vc.create_image(dx, y, image=img, anchor="nw", tags=("vdel",))
        vc.create_text(dx + bw // 2, y + bh // 2, text=name, fill="#ffffff", font=self.f_small, tags=("vdel",))
        vc.tag_bind("vdel", "<Button-1>", lambda e, t=t: self._delete_task(t))
        vc.tag_bind("vdel", "<Enter>", lambda e: vc.configure(cursor="hand2"))
        vc.tag_bind("vdel", "<Leave>", lambda e: vc.configure(cursor=""))

        vw.geometry(f"{w}x{h}+{sx}+{sy}")
        vw.deiconify()
        vw.lift()

    def _delete_task(self, t):
        if self._view_del != t["id"]:
            self._view_del = t["id"]            # arm: button turns into "Confirm delete"
            self._show_view(t["id"], animate=False)
            return
        self._view_del = None
        self._checked.pop(t["id"], None)
        self._hide_view()
        self.store.delete(t)
        self.render()

    def _view_bg(self, w, h, col):
        from PIL import ImageDraw
        S = 2
        img = Image.new("RGBA", (w * S, h * S), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        fill = tuple(min(255, v + 8) for v in self.th["input"]) + (255,)
        d.rounded_rectangle([0, 0, w * S - 1, h * S - 1], radius=self.dp(12) * S, fill=fill,
                            outline=tuple(col) + (190,), width=S)
        return img.resize((w, h), Image.LANCZOS)

    def _open_image(self, path):
        import os
        try:
            os.startfile(path)
        except Exception:
            pass

    def _row(self, t, x0, y, x1, row_h, done, snoozed=False):
        dp, c, th = self.dp, self.canvas, self.th
        tag = "row_" + t["id"]
        self._rows[tag] = t
        self._row_y[tag] = y
        self._row_x[tag] = x0
        ck = self._checked.get(t["id"])
        checked = bool(ck)
        rw = x1 - x0
        hot = self._photo(("hover", rw, row_h), lambda: art.hover(rw, row_h, th, dp(8)))
        blank = self._photo(("blank", rw, row_h), lambda: Image.new("RGBA", (rw, row_h), (0, 0, 0, 1)))
        c.create_image(x0, y, image=blank, anchor="nw", tags=(tag, tag + "_bg"))

        cb = dp(16)
        cbx, cby = x0 + dp(8), y + (row_h - cb) // 2
        if checked:
            cb_off = self._photo(("check", cb, 0), lambda: art.check(cb, th))
            cb_on = self._photo(("check", cb, 1), lambda: art.check(cb, th, hot=True))
        else:
            cb_off = self._photo(("bubble", cb, 0), lambda: art.bubble(cb, th))
            cb_on = self._photo(("bubble", cb, 1), lambda: art.bubble(cb, th, hot=True))
        c.create_image(cbx, cby, image=cb_off, anchor="nw", tags=(tag, tag + "_cb"))

        if checked:
            right, rcol = "→ Done", th["moved"]
        elif t["status"] != t.get("orig_status", t["status"]):
            right, rcol = "Moved", th["moved"]
        elif snoozed:
            right, rcol = "until " + _short_date(t.get("snoozed_until") or ""), th["dim"]
        else:
            right, rcol = _short_date(t.get("started", "")), th["dim"]
        rx = x1 - dp(10)
        c.create_text(rx, y + row_h // 2, text=right, anchor="e", fill=rcol, font=self.f_small, tags=(tag,))
        lx = cbx + cb + dp(9)
        maxw = rx - (self.f_small.measure(right) + dp(10)) - lx
        font = self.f_strike if checked else self.f_body
        title = self._fit(t.get("title") or "Untitled", font, maxw)
        c.create_text(lx, y + row_h // 2, text=title, anchor="w",
                      fill=th["dim"] if (checked or snoozed) else th["text"], font=font, tags=(tag,))

        def enter(_e):
            c.itemconfigure(tag + "_bg", image=hot)
            c.itemconfigure(tag + "_cb", image=cb_on)
            c.configure(cursor="hand2")

        def leave(_e):
            c.itemconfigure(tag + "_bg", image=blank)
            c.itemconfigure(tag + "_cb", image=cb_off)
            c.configure(cursor="")
        c.tag_bind(tag, "<Enter>", enter)
        c.tag_bind(tag, "<Leave>", leave)
        self._click[tag] = lambda: self._toggle(t)

    def place(self, x_center, y_bottom=None, y_top=None):
        """Position by the bottom edge (stack above) or top edge (below)."""
        W = self.dp(self.W)
        x = int(x_center - W / 2)
        y = int(y_bottom - self.h) if y_bottom is not None else int(y_top)
        self.win.geometry(f"+{x}+{y}")


IMG_DIR = task_data.STATE_DIR / "task_images"
IMG_TYPES = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp")


class NewTaskForm:
    """Popup for a new card: title, who assigned it, details, images.

    Opens over the Tasks panel. Ctrl+V pastes a screenshot straight from the
    clipboard; "Add image" picks files. Ctrl+Enter adds, Esc cancels.
    """

    W = 300   # design px, same as the panel

    def __init__(self, panel, title, on_done, desc="", assigned_hint=None):
        self.panel = panel
        self.on_done = on_done
        self.dp = dp = panel.dp
        th = self.th = panel.th
        self.local_id = f"local-{int(time.time() * 1000)}"
        self.images = []          # saved paths
        self._thumbs = []         # PhotoImage refs
        self._pics = {}           # button art refs
        cfg = task_data.config()
        self.people = cfg.get("people") or [{"name": "Me", "id": cfg.get("person_page_id")}]
        self.assigned = self.people[0]
        if assigned_hint:
            for p in self.people:
                if p["name"].lower().startswith(assigned_hint):
                    self.assigned = p
                    break

        self.bg = _hex(th["bot"])
        self.field = _hex(th["input"])
        self.accent = _hex(th["accent"][0])
        fb, fs = panel.f_body, panel.f_small

        win = self.win = tk.Toplevel(panel.host.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg=self.bg)   # rounded corners + accent border come from DWM
        body = tk.Frame(win, bg=self.bg)
        body.pack(fill="both", expand=True)
        pad = dp(14)
        fw = dp(self.W) - 2 * pad          # field width
        r = dp(8)

        tk.Label(body, text="New task", bg=self.bg, fg=th["text"], font=panel.f_title,
                 anchor="w").pack(fill="x", padx=pad, pady=(dp(12), dp(8)))

        def label(t):
            tk.Label(body, text=t, bg=self.bg, fg=th["dim"], font=fs, anchor="w").pack(
                fill="x", padx=pad, pady=(dp(6), dp(3)))

        def round_box(h):
            """Canvas with a rounded field drawn on it; returns (canvas, set_hot)."""
            c = tk.Canvas(body, width=fw, height=h, bg=self.bg, highlightthickness=0, bd=0)
            c.pack(padx=pad, anchor="w")
            off = ImageTk.PhotoImage(art.input_frame(fw, h, th, r))
            on = ImageTk.PhotoImage(art.input_frame(fw, h, th, r, True))
            self._pics[("box", id(c), 0)], self._pics[("box", id(c), 1)] = off, on
            item = c.create_image(0, 0, image=off, anchor="nw")
            return c, lambda hot: c.itemconfigure(item, image=on if hot else off)

        def boxed(widget_maker, lines=1):
            lh = fb.metrics("linespace")
            h = lh * lines + dp(14)
            c, set_hot = round_box(h)
            w = widget_maker(c)
            c.create_window(dp(10), dp(7), window=w, anchor="nw",
                            width=fw - dp(20), height=h - dp(14))
            w.bind("<Button-1>", lambda e: (self.win.focus_force(), w.focus_set()), add="+")
            w.bind("<FocusIn>", lambda e: set_hot(True), add="+")
            w.bind("<FocusOut>", lambda e: set_hot(False), add="+")
            w._box = c
            return w

        label("Task")
        self.title = boxed(lambda f: tk.Entry(
            f, font=fb, relief="flat", bd=0, bg=self.field, fg=th["text"],
            insertbackground=th["text"], highlightthickness=0))
        self.title.insert(0, title)

        label("Assigned by")
        abh = fb.metrics("linespace") + dp(14)
        ab, ab_hot = round_box(abh)
        self.ab = ab
        ab.configure(cursor="hand2")
        self.ab_text = ab.create_text(dp(10), abh // 2, text=self.assigned["name"],
                                      anchor="w", fill=th["text"], font=fb)
        s, cx, cy = dp(12), fw - dp(18), abh // 2
        ab.create_line(cx - s * 0.3, cy - s * 0.15, cx, cy + s * 0.15, cx + s * 0.3,
                       cy - s * 0.15, fill=th["dim"], width=max(1, dp(1.5)),
                       capstyle="round", joinstyle="round")
        ab.bind("<Enter>", lambda e: ab_hot(True))
        ab.bind("<Leave>", lambda e: ab_hot(False))
        chev = ab
        menu = self.menu = tk.Menu(win, tearoff=0, bg=self.field, fg=th["text"],
                                   activebackground=self.accent, activeforeground=CHIP_INK,
                                   font=fb, bd=0, relief="flat")
        for p in self.people:
            menu.add_command(label=p["name"], command=lambda p=p: self._pick(p))

        def open_menu(_e=None):
            menu.tk_popup(ab.winfo_rootx(), ab.winfo_rooty() + ab.winfo_height())
        ab.bind("<Button-1>", open_menu)

        label("Details")
        self.desc = boxed(lambda f: tk.Text(
            f, font=fb, relief="flat", bd=0, bg=self.field, fg=th["text"], height=4,
            wrap="word", insertbackground=th["text"], highlightthickness=0, width=1),
            lines=4)

        if desc:
            self.desc.insert("1.0", desc)

        label("Images")
        self.strip = tk.Frame(body, bg=self.bg)
        self.strip.pack(fill="x", padx=pad)
        self.add_img = self._button(self.strip, "Add image", self._pick_files, primary=False,
                                    w=dp(84), h=dp(26))
        self.add_img.pack(side="left")
        self.hint = tk.Label(self.strip, text="or Ctrl+V", bg=self.bg, fg=th["dim"], font=fs)
        self.hint.pack(side="left", padx=dp(8))

        row = tk.Frame(body, bg=self.bg)
        row.pack(fill="x", padx=pad, pady=(dp(16), dp(14)))
        self.b_add = self._button(row, "Add task", self._submit, primary=True,
                                  w=dp(84), h=dp(28))
        self.b_add.pack(side="right")
        self.b_cancel = self._button(row, "Cancel", self._cancel, primary=False,
                                     w=dp(70), h=dp(28))
        self.b_cancel.pack(side="right", padx=(0, dp(8)))

        win.bind("<Escape>", lambda e: self._cancel())
        win.bind("<Control-Return>", lambda e: self._submit())
        self.title.bind("<Return>", lambda e: self._submit())
        win.bind("<Control-v>", self._paste, add="+")
        win.bind("<Control-V>", self._paste, add="+")

        self._place()
        win.after(30, lambda: (win.focus_force(),
                               (self.desc if title else self.title).focus_set()))

    # ---------- bits ----------

    def _button(self, parent, text, cmd, primary, w, h):
        th, dp = self.th, self.dp
        if primary:
            a0, a1 = th["accent"]
            off = art.gel(w, h, a0, a1)
            on = art.gel(w, h, art._lighter(a0, 0.3), art._lighter(a1, 0.2))
            ink = CHIP_INK
        else:
            off = art.input_frame(w, h, th, dp(8))
            on = art.input_frame(w, h, th, dp(8), True)
            ink = th["text"]
        bg = tuple(int(self.bg[i:i + 2], 16) for i in (1, 3, 5))

        def flat(img):
            base = Image.new("RGBA", img.size, bg + (255,))
            base.alpha_composite(img.convert("RGBA"))
            return ImageTk.PhotoImage(base.convert("RGB"))
        p_off, p_on = flat(off), flat(on)
        self._pics[(text, 0)], self._pics[(text, 1)] = p_off, p_on
        b = tk.Label(parent, image=p_off, text=text, compound="center", fg=ink,
                     font=self.panel.f_chip, bg=self.bg, bd=0, cursor="hand2")
        b.bind("<Enter>", lambda e: b.configure(image=p_on))
        b.bind("<Leave>", lambda e: b.configure(image=p_off))
        b.bind("<Button-1>", lambda e: cmd())
        return b

    def _place(self):
        p = self.panel
        self.win.update_idletasks()
        x, y = p.win.winfo_rootx(), p.win.winfo_rooty()
        h = self.win.winfo_reqheight()
        area = None
        try:
            import sys
            mwa = getattr(sys.modules.get("__main__"), "monitor_work_area", None)
            area = mwa(x + self.dp(20), y + self.dp(20)) if mwa else None
        except Exception:
            pass
        if area:
            left, top, right, bot = area
            x = max(left + self.dp(4), min(x, right - self.dp(self.W) - self.dp(4)))
            y = max(top + self.dp(4), min(y, bot - h - self.dp(4)))
        self.win.geometry(f"{self.dp(self.W)}x{h}+{x}+{y}")
        self._round_corners()

    def _round_corners(self):
        """Windows 11: rounded corners and an accent-coloured border from DWM."""
        if getattr(self, "_rounded", False):
            return
        try:
            import ctypes
            self.win.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.win.winfo_id()) or self.win.winfo_id()
            dwm = ctypes.windll.dwmapi
            pref = ctypes.c_int(2)   # DWMWCP_ROUND
            dwm.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref))
            import halloween as hw
            r, g, b = hw.VIOLET   # purple border, like the panel's inner line
            col = ctypes.c_uint(r | (g << 8) | (b << 16))   # COLORREF
            dwm.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(col), ctypes.sizeof(col))
            self._rounded = True
        except Exception:
            pass

    def lift(self):
        try:
            self.win.deiconify()
            self.win.lift()
            self.win.focus_force()
        except Exception:
            pass

    def _pick(self, p):
        self.assigned = p
        self.ab.itemconfigure(self.ab_text, text=p["name"])

    # ---------- images ----------

    def _save_image(self, img=None, src=None):
        IMG_DIR.mkdir(parents=True, exist_ok=True)
        n = 1
        while (IMG_DIR / f"{self.local_id}-{n}.png").exists():
            n += 1
        try:
            if img is None:
                img = Image.open(src)
            out = IMG_DIR / f"{self.local_id}-{n}.png"
            img.convert("RGBA" if img.mode in ("RGBA", "LA", "P") else "RGB").save(out)
        except Exception:
            return
        self.images.append(str(out))
        self._render_thumbs()

    def _pick_files(self):
        from tkinter import filedialog
        self.win.attributes("-topmost", False)
        try:
            paths = filedialog.askopenfilenames(
                parent=self.win, title="Add images",
                filetypes=[("Images", " ".join("*" + e for e in IMG_TYPES))])
        finally:
            try:
                self.win.attributes("-topmost", True)
                self.lift()
            except Exception:
                pass
        for p in paths or ():
            self._save_image(src=p)

    def _paste(self, _e=None):
        try:
            from PIL import ImageGrab
            got = ImageGrab.grabclipboard()
        except Exception:
            got = None
        if isinstance(got, Image.Image):
            self._save_image(img=got)
            return "break"
        if isinstance(got, list):
            files = [f for f in got if str(f).lower().endswith(IMG_TYPES)]
            for f in files:
                self._save_image(src=f)
            if files:
                return "break"
        return None   # plain text: the field pastes it as usual

    def _remove(self, path):
        if path in self.images:
            self.images.remove(path)
            try:
                Path(path).unlink()
            except Exception:
                pass
        self._render_thumbs()

    def _render_thumbs(self):
        dp, th = self.dp, self.th
        for w in list(self.strip.winfo_children()):
            if w not in (self.add_img, self.hint):
                w.destroy()
        self._thumbs = []
        self.add_img.pack_forget()
        self.hint.pack_forget()
        s = dp(44)
        for path in self.images[:4]:
            try:
                im = Image.open(path)
                im.thumbnail((int(s * 1.6), s), Image.LANCZOS)
            except Exception:
                continue
            ph = ImageTk.PhotoImage(im)
            self._thumbs.append(ph)
            cell = tk.Frame(self.strip, bg=self.bg)
            cell.pack(side="left", padx=(0, dp(6)))
            tk.Label(cell, image=ph, bg=self.field, bd=0).pack()
            x = tk.Label(cell, text="✕", bg=self.field, fg=th["text"],
                         font=self.panel.f_small, cursor="hand2", padx=dp(3), pady=0)
            x.place(relx=1.0, rely=0.0, anchor="ne")
            x.bind("<Button-1>", lambda e, p=path: self._remove(p))
        if len(self.images) > 4:
            tk.Label(self.strip, text=f"+{len(self.images) - 4}", bg=self.bg, fg=th["dim"],
                     font=self.panel.f_small).pack(side="left", padx=(0, dp(6)))
        self.add_img.pack(side="left")
        if not self.images:
            self.hint.pack(side="left", padx=dp(8))
        self._place()

    # ---------- finish ----------

    def _close(self, data):
        try:
            self.win.destroy()
        except Exception:
            pass
        self.on_done(data)

    def _cancel(self):
        for p in list(self.images):
            try:
                Path(p).unlink()
            except Exception:
                pass
        self._close(None)

    def _submit(self):
        title = self.title.get().strip()
        if not title:
            self.title.focus_set()
            self.title.focus_set()
            return "break"
        me = (task_data.config().get("person_page_id") or "").replace("-", "")
        mine = self.assigned.get("id") == me
        self._close({
            "title": title,
            "assigned_by": self.assigned.get("id"),
            "assigned_name": "" if mine else self.assigned.get("name"),
            "description": self.desc.get("1.0", "end").strip(),
            "images": list(self.images),
            "local_id": self.local_id,
        })
        return "break"

"""'Task made' speech bubble over the crow.

Whoever creates a Notion card for you (a daily check-in, a Claude chat)
appends a notice with tasks.notify_task_made(...) -> state/task_notices.json.
The pet checks that file on its poll loop and pops one bubble per notice:

    Task made
    <title>
    <description, up to 3 lines>
    [img] [img] [img]      small squares, if the card has images

Same witchy card art as the sessions card, tail pointing at the crow.
Stays ~9s (hovering keeps it open), click it to dismiss.
"""

import json
import sys
import time
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path

from PIL import Image, ImageDraw, ImageTk

STATE = Path(__file__).resolve().parent / "state"
NOTICES = STATE / "task_notices.json"
SHOW_MS = 9000


def _read():
    try:
        d = json.loads(NOTICES.read_text(encoding="utf-8"))
        return d if isinstance(d, list) else []
    except Exception:
        return []


def _write(items):
    tmp = NOTICES.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(NOTICES)


class TaskBubble:
    def __init__(self, host):
        self.host = host
        m = sys.modules["__main__"]
        self.dp = m.dp
        self.key = m.TRANSPARENT_KEY
        self.u = m.UI_SCALE
        self.tail_w, self.tail_h = m.TAIL_W, m.TAIL_H
        self.work_area = m.monitor_work_area
        self.art = getattr(m, "halloween_art", None)
        self.win = None
        self.current = None
        self._mtime = 0
        self._hide_after = None
        self._refs = []
        self.f_label = tkfont.Font(family="Segoe UI Semibold", size=8)
        self.f_title = tkfont.Font(family="Segoe UI Semibold", size=10)
        self.f_body = tkfont.Font(family="Segoe UI", size=9)

    # ---------- queue ----------

    def check(self):
        """Called from the pet's poll loop: show the next notice, if any."""
        if self.current is not None:
            return
        try:
            mt = NOTICES.stat().st_mtime
        except OSError:
            return
        items = _read()
        if not items:
            self._mtime = mt
            return
        if getattr(self.host, "_usage_visible", False):
            return   # wait until the panels are closed
        self.current = items[0]
        try:
            self._show(items[0])
        except Exception as e:
            try:
                (STATE / "err.log").open("a", encoding="utf-8").write(f"task bubble: {e!r}\n")
            except Exception:
                pass
            self._done()

    def _done(self, _e=None):
        if self._hide_after:
            try:
                self.host.root.after_cancel(self._hide_after)
            except Exception:
                pass
            self._hide_after = None
        if self.win is not None:
            try:
                self.win.destroy()
            except Exception:
                pass
            self.win = None
        cur, self.current = self.current, None
        items = _read()
        if cur in items:
            items.remove(cur)
        elif items:
            items.pop(0)
        try:
            _write(items)
        except Exception:
            pass

    # ---------- drawing ----------

    def _wrap(self, text, font, width, max_lines):
        words, lines, cur = (text or "").split(), [], ""
        for w in words:
            nxt = (cur + " " + w).strip()
            if cur and font.measure(nxt) > width:
                lines.append(cur)
                cur = w
                if len(lines) == max_lines:
                    break
            else:
                cur = nxt
        else:
            if cur:
                lines.append(cur)
        if len(lines) == max_lines and len(" ".join(lines)) < len(text or "") - 1:
            last = lines[-1]
            while last and font.measure(last + "…") > width:
                last = last[:-1]
            lines[-1] = last.rstrip() + "…"
        return lines

    def _thumb(self, path, s):
        im = Image.open(path).convert("RGBA")
        w, h = im.size
        side = min(w, h)
        im = im.crop(((w - side) // 2, (h - side) // 2, (w + side) // 2, (h + side) // 2))
        im = im.resize((s, s), Image.LANCZOS)
        mask = Image.new("L", (s * 3, s * 3), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, s * 3 - 1, s * 3 - 1], radius=self.dp(5) * 3, fill=255)
        im.putalpha(mask.resize((s, s), Image.LANCZOS).point(lambda v: 255 if v > 128 else 0))
        return im

    def _show(self, n):
        dp, host = self.dp, self.host
        pad = dp(14)
        cw = dp(260)
        inner = cw - 2 * pad
        title_l = self._wrap(n.get("title") or "New task", self.f_title, inner, 2)
        desc_l = self._wrap(n.get("desc") or "", self.f_body, inner, 3)
        thumbs = []
        s = dp(36)
        for pth in (n.get("images") or [])[:5]:
            try:
                if Path(pth).exists():
                    thumbs.append(self._thumb(pth, s))
            except Exception:
                pass
        lh_t = self.f_title.metrics("linespace")
        lh_b = self.f_body.metrics("linespace")
        ch = (pad + self.f_label.metrics("linespace") + dp(4) + len(title_l) * lh_t
              + (dp(4) + len(desc_l) * lh_b if desc_l else 0)
              + (dp(10) + s if thumbs else 0) + pad)

        # Where: centred over the crow, nudged onto its monitor.
        host.root.update_idletasks()
        crab_x = host.root.winfo_x() + host.crab_label.winfo_x()
        crab_y = host.root.winfo_y() + host.crab_label.winfo_y()
        crab_w = host.crab_label.winfo_width()
        cx = crab_x + crab_w // 2
        top_y = crab_y
        if getattr(host, "_pill_window_visible", False):
            try:
                top_y = min(top_y, host.pill_window.winfo_y())
            except Exception:
                pass

        if self.art is not None:
            mx, mt, _mb = self.art.margins(self.u)
        else:
            mx, mt = dp(4), dp(4)
        x = cx - mx - cw // 2
        area = self.work_area(cx, crab_y + dp(20))
        if area:
            left, _t, right, _b = area
            x = max(left + dp(4) - mx, min(x, right - cw - mx - dp(4)))
        tail = max(dp(22), min(cx - x - mx, cw - dp(22)))

        if self.art is not None:
            img, (mx, mt) = self.art.card_chrome(cw, ch, tail, self.tail_w, self.tail_h, dp(14), self.u)
        else:
            img = Image.new("RGBA", (cw + 2 * mx, ch + mt + self.tail_h), (26, 19, 37, 255))
        W, H = img.size

        win = self.win = tk.Toplevel(host.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        try:
            win.attributes("-transparentcolor", self.key)
        except tk.TclError:
            pass
        win.configure(bg=self.key)
        c = tk.Canvas(win, width=W, height=H, bg=self.key, highlightthickness=0, bd=0, cursor="hand2")
        c.pack()
        bg = ImageTk.PhotoImage(img)
        self._refs = [bg]
        c.create_image(0, 0, image=bg, anchor="nw")

        x0, y = mx + pad, mt + pad
        c.create_text(x0, y, text="Task made", anchor="nw", fill="#ffcf6e", font=self.f_label)
        y += self.f_label.metrics("linespace") + dp(4)
        for ln in title_l:
            c.create_text(x0, y, text=ln, anchor="nw", fill="#f3f0ff", font=self.f_title)
            y += lh_t
        if desc_l:
            y += dp(4)
            for ln in desc_l:
                c.create_text(x0, y, text=ln, anchor="nw", fill="#b9b0d8", font=self.f_body)
                y += lh_b
        if thumbs:
            y += dp(10)
            tx = x0
            for t in thumbs:
                ph = ImageTk.PhotoImage(t)
                self._refs.append(ph)
                c.create_image(tx, y, image=ph, anchor="nw")
                tx += s + dp(6)

        # tail tip sits just above the crow (or its status card)
        y_win = top_y + dp(10) - (mt + ch + self.tail_h)
        win.geometry(f"{W}x{H}+{x}+{y_win}")
        c.bind("<Button-1>", self._done)
        c.bind("<Enter>", lambda e: self._hold(True))
        c.bind("<Leave>", lambda e: self._hold(False))
        self._hold(False)

    def _hold(self, hovering):
        if self._hide_after:
            try:
                self.host.root.after_cancel(self._hide_after)
            except Exception:
                pass
            self._hide_after = None
        if not hovering:
            self._hide_after = self.host.root.after(SHOW_MS, self._done)

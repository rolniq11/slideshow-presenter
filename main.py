#!/usr/bin/env python3
"""
Slideshow Presenter
--------------------
A lightweight photo viewer + slideshow app with a dark, photo-first look.

- Setup window: your folders shown as cover tiles, with the order,
  subfolder, interval and caption options underneath. Play starts the
  fullscreen slideshow; Browse (or clicking a tile) opens the viewer.
- Viewer window: opened when the app is launched on a picture (e.g. via
  "Open With" / double-click). Shows the picture with a floating control bar
  that fades out, and a filmstrip of thumbnails to jump between pictures.
  The fullscreen slideshow is started manually from there.

Standard library + Pillow only (no heavyweight frameworks).
"""

import json
import os
import queue
import random
import re
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from tkinter import filedialog, messagebox
from urllib.parse import unquote, urlparse

try:
    from PIL import Image, ImageDraw, ImageOps, ImageTk
except ImportError:
    print("Pillow is required. Install it with: pip3 install pillow")
    sys.exit(1)

APP_NAME = "Slideshow Presenter"
CONFIG_DIR = os.path.join(os.path.expanduser("~"), ".config", "slideshow-presenter")
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tiff", ".tif", ".webp"}

DEFAULT_INTERVAL = 5  # seconds
CONTROLS_HIDE_DELAY_MS = 2500
INTERVAL_CHOICES = [2, 3, 5, 8, 10, 15, 20, 30, 60]

# (label shown in the UI, internal key stored in config.json)
# "date_newest"/"date_oldest" keep their original keys (modification date)
# so existing config files keep working.
ORDER_OPTIONS = [
    ("Shuffle (random)", "random"),
    ("Name (A → Z)", "name"),
    ("Name (Z → A)", "name_desc"),
    ("Date modified (newest first)", "date_newest"),
    ("Date modified (oldest first)", "date_oldest"),
    ("Date added (newest first)", "added_newest"),
    ("Date added (oldest first)", "added_oldest"),
    ("Date taken (newest first)", "taken_newest"),
    ("Date taken (oldest first)", "taken_oldest"),
    ("File size (largest first)", "size_desc"),
    ("File size (smallest first)", "size_asc"),
    ("Folder, then name", "folder"),
]
ORDER_KEYS = {key for _label, key in ORDER_OPTIONS}
DEFAULT_ORDER = "random"

DEFAULT_CONFIG = {
    "folders": [],
    "interval": DEFAULT_INTERVAL,
    "show_captions": True,
    "order": DEFAULT_ORDER,
    # Setup window: scan subfolders of the chosen folders (original behaviour).
    "include_subfolders": True,
    # Viewer opened on a clicked picture: only that picture's folder by default.
    "viewer_include_subfolders": False,
    "show_filmstrip": True,
}

# -- theme ------------------------------------------------------------------
BG = "#111111"          # window background
VIEWER_BG = "#0b0b0b"   # behind photos
SURFACE = "#1d1d1d"     # tiles
SURFACE_HI = "#2a2a2a"  # hover
CHIP = "#222222"        # floating bars, buttons
BORDER = "#333333"
TEXT = "#eeeeee"
MUTED = "#9a9a9a"
FAINT = "#5e5e5e"
ACCENT = "#f0997b"      # coral
ACCENT_HI = "#f5b29a"
ON_ACCENT = "#4a1b0c"

FONTS = {}


def init_fonts(root):
    families = set(tkfont.families(root))
    family = next(
        (f for f in ("Segoe UI", "Ubuntu", "Cantarell", "Noto Sans", "DejaVu Sans") if f in families),
        "TkDefaultFont",
    )
    FONTS["title"] = tkfont.Font(root, family=family, size=18, weight="bold")
    FONTS["body"] = tkfont.Font(root, family=family, size=10)
    FONTS["bold"] = tkfont.Font(root, family=family, size=10, weight="bold")
    FONTS["small"] = tkfont.Font(root, family=family, size=9)
    FONTS["big"] = tkfont.Font(root, family=family, size=12)


def dark_title_bar(win):
    """Ask Windows 10/11 to draw a dark title bar (no-op elsewhere)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        win.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id())
        value = ctypes.c_int(1)
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (new, old)
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, attr, ctypes.byref(value), ctypes.sizeof(value)
            ) == 0:
                break
    except Exception:
        pass


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------

def load_config():
    data = dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        if isinstance(loaded, dict):
            data.update(loaded)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass
    if data.get("order") not in ORDER_KEYS:
        data["order"] = DEFAULT_ORDER
    data["interval"] = _parse_interval(data.get("interval"))
    return data


def save_config(config):
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2)
    except OSError as exc:
        print(f"[slideshow-presenter] could not save settings: {exc}", file=sys.stderr)


def update_config(**changes):
    """Load the config, apply `changes`, save it, and return it."""
    cfg = load_config()
    cfg.update(changes)
    save_config(cfg)
    return cfg


def _parse_interval(value):
    try:
        return max(1, int(float(value)))
    except (TypeError, ValueError):
        return DEFAULT_INTERVAL


# ---------------------------------------------------------------------------
# scanning & ordering
# ---------------------------------------------------------------------------

def is_image(path):
    return os.path.splitext(path)[1].lower() in IMAGE_EXTENSIONS


def scan_images(folders, recursive=True):
    """Collect image file paths from the given folders, optionally
    including everything in their subfolders."""
    images = []
    seen = set()
    for folder in folders:
        if not os.path.isdir(folder):
            continue
        if recursive:
            walker = os.walk(folder)
        else:
            try:
                names = os.listdir(folder)
            except OSError:
                continue
            walker = [(folder, [], names)]
        for root, _dirs, files in walker:
            for name in files:
                if not is_image(name):
                    continue
                path = os.path.abspath(os.path.join(root, name))
                if not os.path.isfile(path):
                    continue
                key = os.path.normcase(path)
                if key not in seen:
                    seen.add(key)
                    images.append(path)
    return images


def _natural_key(text):
    """'img2' sorts before 'img10'."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", text)]


def _safe_stat(path):
    try:
        return os.stat(path)
    except OSError:
        return None


def _mtime(path):
    st = _safe_stat(path)
    return st.st_mtime if st else 0


def _added_time(path):
    """When the file was created / added to this location.

    Windows: st_ctime is the creation time. macOS/BSD (and Linux on newer
    Pythons) expose st_birthtime. Otherwise fall back to st_ctime, which on
    Linux changes when the file is copied/moved in — a close approximation.
    """
    st = _safe_stat(path)
    if st is None:
        return 0
    birth = getattr(st, "st_birthtime", None)
    if birth:
        return birth
    return st.st_ctime


def _size(path):
    st = _safe_stat(path)
    return st.st_size if st else 0


def _date_taken(path):
    """EXIF 'date taken', falling back to modification time."""
    try:
        with Image.open(path) as im:
            exif = im.getexif()
            values = []
            try:
                sub = exif.get_ifd(0x8769)  # Exif sub-IFD
                values += [sub.get(36867), sub.get(36868)]  # DateTimeOriginal, Digitized
            except Exception:
                pass
            values.append(exif.get(306))  # DateTime
            for val in values:
                if not val:
                    continue
                try:
                    return time.mktime(time.strptime(str(val).strip()[:19], "%Y:%m:%d %H:%M:%S"))
                except (ValueError, OverflowError):
                    continue
    except Exception:
        pass
    return _mtime(path)


def order_images(images, order):
    """Sort/shuffle an image list in place according to `order`."""
    name_key = lambda p: (_natural_key(os.path.basename(p)), p.lower())
    if order == "name":
        images.sort(key=name_key)
    elif order == "name_desc":
        images.sort(key=name_key, reverse=True)
    elif order == "date_newest":
        images.sort(key=_mtime, reverse=True)
    elif order == "date_oldest":
        images.sort(key=_mtime)
    elif order == "added_newest":
        images.sort(key=_added_time, reverse=True)
    elif order == "added_oldest":
        images.sort(key=_added_time)
    elif order == "taken_newest":
        images.sort(key=_date_taken, reverse=True)
    elif order == "taken_oldest":
        images.sort(key=_date_taken)
    elif order == "size_desc":
        images.sort(key=_size, reverse=True)
    elif order == "size_asc":
        images.sort(key=_size)
    elif order == "folder":
        images.sort(key=lambda p: (_natural_key(os.path.dirname(p)), _natural_key(os.path.basename(p))))
    else:  # "random" or unknown
        random.shuffle(images)


def _order_label(key):
    for label, k in ORDER_OPTIONS:
        if k == key:
            return label
    return ORDER_OPTIONS[0][0]


def _same_path(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _index_of(images, path):
    if path is None:
        return -1
    for i, p in enumerate(images):
        if _same_path(p, path):
            return i
    return -1


# ---------------------------------------------------------------------------
# image loading
# ---------------------------------------------------------------------------

def load_image(path, target_size=None):
    """Open an image, apply its EXIF rotation and return an RGB PIL image.
    For JPEGs, `target_size` lets Pillow decode at a reduced resolution,
    which makes big camera photos load much faster."""
    img = Image.open(path)
    if target_size:
        try:
            img.draft("RGB", target_size)
        except Exception:
            pass
    img = ImageOps.exif_transpose(img)
    if img.mode != "RGB":
        img = img.convert("RGB")
    else:
        img.load()
    return img


def make_thumbnail(path, size, radius=6):
    """Cropped-to-fill thumbnail with transparent rounded corners (RGBA)."""
    img = load_image(path, (size[0] * 2, size[1] * 2))
    img = ImageOps.fit(img, size, Image.LANCZOS).convert("RGBA")
    if radius:
        mask = Image.new("L", size, 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius, fill=255)
        img.putalpha(mask)
    return img


_EXECUTOR = ThreadPoolExecutor(max_workers=4)


class BackgroundJobs:
    """Run work on a thread pool and deliver results on the Tk thread."""

    def __init__(self, widget):
        self.widget = widget
        self.q = queue.Queue()
        self.alive = True
        self._poll()

    def submit(self, func, callback, *args):
        def run():
            try:
                result = func(*args)
            except Exception as exc:
                print(f"[slideshow-presenter] background job failed: {exc}", file=sys.stderr)
                result = None
            self.q.put((callback, result))

        _EXECUTOR.submit(run)

    def _poll(self):
        if not self.alive:
            return
        try:
            while True:
                callback, result = self.q.get_nowait()
                try:
                    callback(result)
                except Exception as exc:
                    print(f"[slideshow-presenter] callback failed: {exc}", file=sys.stderr)
        except queue.Empty:
            pass
        try:
            self.widget.after(40, self._poll)
        except tk.TclError:
            self.alive = False

    def stop(self):
        self.alive = False


# ---------------------------------------------------------------------------
# drawing helpers & custom widgets
# ---------------------------------------------------------------------------

def round_rect(canvas, x1, y1, x2, y2, r, **kw):
    r = max(0, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
           x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return canvas.create_polygon(pts, smooth=True, splinesteps=16, **kw)


# Icons are drawn as shapes, so they look crisp and don't depend on fonts.
def icon_prev(c, x, y, color, tags=()):
    c.create_line(x + 3, y - 6, x - 3, y, x + 3, y + 6, fill=color, width=2,
                  capstyle=tk.ROUND, joinstyle=tk.ROUND, tags=tags)


def icon_next(c, x, y, color, tags=()):
    c.create_line(x - 3, y - 6, x + 3, y, x - 3, y + 6, fill=color, width=2,
                  capstyle=tk.ROUND, joinstyle=tk.ROUND, tags=tags)


def icon_play(c, x, y, color, tags=()):
    c.create_polygon(x - 4, y - 6, x - 4, y + 6, x + 6, y, fill=color, outline=color,
                     joinstyle=tk.ROUND, tags=tags)


def icon_pause(c, x, y, color, tags=()):
    c.create_rectangle(x - 5, y - 6, x - 2, y + 6, fill=color, outline="", tags=tags)
    c.create_rectangle(x + 2, y - 6, x + 5, y + 6, fill=color, outline="", tags=tags)


def icon_dots(c, x, y, color, tags=()):
    for dx in (-6, 0, 6):
        c.create_oval(x + dx - 1.8, y - 1.8, x + dx + 1.8, y + 1.8, fill=color, outline="", tags=tags)


def icon_close(c, x, y, color, tags=()):
    c.create_line(x - 5, y - 5, x + 5, y + 5, fill=color, width=2, capstyle=tk.ROUND, tags=tags)
    c.create_line(x - 5, y + 5, x + 5, y - 5, fill=color, width=2, capstyle=tk.ROUND, tags=tags)


def icon_plus(c, x, y, color, tags=()):
    c.create_line(x - 5, y, x + 5, y, fill=color, width=2, capstyle=tk.ROUND, tags=tags)
    c.create_line(x, y - 5, x, y + 5, fill=color, width=2, capstyle=tk.ROUND, tags=tags)


def icon_minus(c, x, y, color, tags=()):
    c.create_line(x - 5, y, x + 5, y, fill=color, width=2, capstyle=tk.ROUND, tags=tags)


def icon_chevron_down(c, x, y, color, tags=()):
    c.create_line(x - 4, y - 2, x, y + 2, x + 4, y - 2, fill=color, width=2,
                  capstyle=tk.ROUND, joinstyle=tk.ROUND, tags=tags)


def icon_grid(c, x, y, color, tags=()):
    for dx in (-4, 3):
        for dy in (-4, 3):
            c.create_rectangle(x + dx - 2, y + dy - 2, x + dx + 2, y + dy + 2, fill=color, outline="", tags=tags)


ICON_W = 14


def dark_menu(parent):
    return tk.Menu(parent, tearoff=0, bg=SURFACE, fg=TEXT, activebackground=SURFACE_HI,
                   activeforeground=TEXT, selectcolor=ACCENT, bd=0, relief=tk.FLAT,
                   font=FONTS["body"])


class PillButton(tk.Canvas):
    """Rounded button drawn on a canvas. kind: primary | secondary | ghost."""

    def __init__(self, parent, text="", command=None, kind="secondary", icon=None,
                 trailing=None, bg=BG, height=34, padx=16, font=None):
        super().__init__(parent, height=height, bg=bg, highlightthickness=0, bd=0, cursor="hand2")
        self.text, self.icon, self.trailing = text, icon, trailing
        self.command, self.kind, self.padx, self.h = command, kind, padx, height
        self.font = font or FONTS["body"]
        self.parent_bg = bg
        self.hover = False
        self.bind("<Enter>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))
        self.bind("<ButtonRelease-1>", self._on_click)
        self._draw()

    def _set_hover(self, value):
        self.hover = value
        self._draw()

    def _colors(self):
        if self.kind == "primary":
            return (ACCENT_HI if self.hover else ACCENT), None, ON_ACCENT
        if self.kind == "ghost":
            return (SURFACE_HI if self.hover else self.parent_bg), None, TEXT
        return (SURFACE_HI if self.hover else CHIP), BORDER, TEXT

    def _content_width(self):
        w = 0
        if self.icon:
            w += ICON_W
        if self.text:
            w += (8 if self.icon else 0) + self.font.measure(self.text)
        if self.trailing:
            w += 8 + 10
        return w

    def _draw(self):
        self.delete("all")
        cw = self._content_width()
        w = max(cw + 2 * self.padx, self.h)
        self.config(width=w)
        fill, outline, fg = self._colors()
        round_rect(self, 1, 1, w - 1, self.h - 1, (self.h - 2) / 2, fill=fill, outline=outline or fill)
        x, cy = (w - cw) / 2, self.h / 2
        if self.icon:
            self.icon(self, x + ICON_W / 2, cy, fg)
            x += ICON_W + (8 if self.text else 0)
        if self.text:
            self.create_text(x, cy, text=self.text, anchor="w", font=self.font, fill=fg)
            x += self.font.measure(self.text) + 8
        if self.trailing:
            self.trailing(self, x + 5, cy, fg)

    def set_text(self, text):
        self.text = text
        self._draw()

    def _on_click(self, event):
        if self.command and 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.h:
            self.command()


class Toggle(tk.Canvas):
    """A switch with a label, bound to a BooleanVar."""

    def __init__(self, parent, text, variable, command=None, bg=BG):
        self.font = FONTS["body"]
        self.text, self.var, self.command = text, variable, command
        self.enabled = True
        super().__init__(parent, width=36 + 10 + self.font.measure(text) + 2, height=30, bg=bg,
                         highlightthickness=0, bd=0, cursor="hand2")
        self.bind("<ButtonRelease-1>", self._toggle)
        self._trace = variable.trace_add("write", lambda *_: self._draw())
        self.bind("<Destroy>", lambda e: self._untrace())
        self._draw()

    def _untrace(self):
        try:
            self.var.trace_remove("write", self._trace)
        except Exception:
            pass

    def set_enabled(self, enabled):
        self.enabled = enabled
        self.config(cursor="hand2" if enabled else "")
        self._draw()

    def _toggle(self, _event=None):
        if not self.enabled:
            return
        self.var.set(not self.var.get())
        if self.command:
            self.command()

    def _draw(self):
        self.delete("all")
        on = bool(self.var.get())
        track = ACCENT if on and self.enabled else SURFACE_HI
        round_rect(self, 1, 6, 35, 24, 9, fill=track, outline=track)
        kx = 26 if on else 10
        knob = "#ffffff" if self.enabled else FAINT
        self.create_oval(kx - 7, 8, kx + 7, 22, fill=knob, outline="")
        self.create_text(46, 15, text=self.text, anchor="w", font=self.font,
                         fill=TEXT if self.enabled else FAINT)


class Stepper(tk.Frame):
    """[−] 5 s [+] bound to an IntVar."""

    def __init__(self, parent, label, variable, lo=1, hi=3600, suffix=" s", command=None, bg=BG):
        super().__init__(parent, bg=bg)
        self.var, self.lo, self.hi, self.suffix, self.command = variable, lo, hi, suffix, command
        tk.Label(self, text=label, bg=bg, fg=MUTED, font=FONTS["body"]).pack(side=tk.LEFT, padx=(0, 8))
        PillButton(self, icon=icon_minus, command=lambda: self._step(-1), bg=bg, height=30, padx=8).pack(side=tk.LEFT)
        self.label = tk.Label(self, bg=bg, fg=TEXT, font=FONTS["bold"], width=5)
        self.label.pack(side=tk.LEFT)
        PillButton(self, icon=icon_plus, command=lambda: self._step(1), bg=bg, height=30, padx=8).pack(side=tk.LEFT)
        self._trace = variable.trace_add("write", lambda *_: self._refresh())
        self.bind("<Destroy>", lambda e: self._untrace())
        self._refresh()

    def _untrace(self):
        try:
            self.var.trace_remove("write", self._trace)
        except Exception:
            pass

    def _step(self, delta):
        self.var.set(max(self.lo, min(self.hi, self.var.get() + delta)))
        if self.command:
            self.command()

    def _refresh(self):
        try:
            self.label.config(text=f"{self.var.get()}{self.suffix}")
        except (tk.TclError, ValueError):
            pass


class CanvasPillBar:
    """A floating rounded control bar drawn directly on a canvas, so it can
    sit on top of the photo and be shown/hidden as a whole."""

    H = 42

    def __init__(self, canvas):
        self.canvas = canvas
        self.font = FONTS["body"]
        self.items = []
        self.tag = f"pillbar{id(self)}"
        self.visible = True
        self.anchor = None
        self.bbox = None

    def add(self, key, icon=None, text=None, command=None, accent=False, min_w=0, muted=False):
        self.items.append(dict(key=key, icon=icon, text=text, command=command,
                               accent=accent, min_w=min_w, muted=muted))

    def update(self, key, **changes):
        for item in self.items:
            if item["key"] == key:
                item.update(changes)
        self.redraw()

    def place(self, cx, bottom):
        self.anchor = (cx, bottom)
        self.redraw()

    def _width(self, item):
        w = 0
        if item["icon"]:
            w += ICON_W
        if item["text"]:
            w += (6 if item["icon"] else 0) + self.font.measure(item["text"])
        return max(w + 24, item["min_w"], 36)

    def redraw(self):
        c = self.canvas
        c.delete(self.tag)
        if not self.anchor:
            return
        cx, bottom = self.anchor
        widths = [self._width(it) for it in self.items]
        total = sum(widths) + 10
        x0, y0 = cx - total / 2, bottom - self.H
        round_rect(c, x0, y0, x0 + total, bottom, self.H / 2, fill=CHIP, outline=BORDER, tags=(self.tag,))
        x, cy = x0 + 5, y0 + self.H / 2
        for item, w in zip(self.items, widths):
            itag = f"{self.tag}_{item['key']}"
            if item["accent"]:
                fill, hover, fg = ACCENT, ACCENT_HI, ON_ACCENT
            else:
                fill, hover = CHIP, SURFACE_HI
                fg = MUTED if (item["muted"] or not item["command"]) else TEXT
            bg = round_rect(c, x, y0 + 5, x + w, bottom - 5, (self.H - 10) / 2,
                            fill=fill, outline=fill, tags=(self.tag, itag))
            content = (ICON_W if item["icon"] else 0) + (
                (6 if item["icon"] else 0) + self.font.measure(item["text"]) if item["text"] else 0)
            sx = x + (w - content) / 2
            if item["icon"]:
                item["icon"](c, sx + ICON_W / 2, cy, fg, (self.tag, itag))
                sx += ICON_W + 6
            if item["text"]:
                c.create_text(sx, cy, text=item["text"], anchor="w", font=self.font, fill=fg,
                              tags=(self.tag, itag))
            if item["command"]:
                cmd = item["command"]
                c.tag_bind(itag, "<Enter>", lambda e, b=bg, h=hover: (c.itemconfigure(b, fill=h, outline=h),
                                                                      c.config(cursor="hand2")))
                c.tag_bind(itag, "<Leave>", lambda e, b=bg, f=fill: (c.itemconfigure(b, fill=f, outline=f),
                                                                     c.config(cursor="")))
                c.tag_bind(itag, "<ButtonRelease-1>", lambda e, cmd=cmd: cmd())
            x += w
        self.bbox = (x0, y0, x0 + total, bottom)
        c.itemconfigure(self.tag, state="normal" if self.visible else "hidden")
        c.tag_raise(self.tag)

    def show(self):
        self.visible = True
        self.canvas.itemconfigure(self.tag, state="normal")

    def hide(self):
        self.visible = False
        self.canvas.itemconfigure(self.tag, state="hidden")

    def contains(self, x, y):
        if not self.bbox:
            return False
        x0, y0, x1, y1 = self.bbox
        return x0 <= x <= x1 and y0 <= y <= y1


def draw_chip_text(canvas, x, y, parts, tag, anchor="nw"):
    """A rounded dark chip with text parts [(text, font, color), ...]."""
    canvas.delete(tag)
    if not parts:
        return
    cx = x + 14
    cy = y + 17
    ids = []
    for text, font, color in parts:
        t = canvas.create_text(cx, cy, text=text, anchor="w", font=font, fill=color, tags=(tag,))
        ids.append(t)
        cx = canvas.bbox(t)[2] + 10
    right = cx + 4
    if anchor == "sw":
        canvas.move(tag, 0, -34)
        y -= 34
    rect = round_rect(canvas, x, y, right, y + 34, 17, fill=CHIP, outline=BORDER, tags=(tag,))
    canvas.tag_lower(rect, ids[0])


# ---------------------------------------------------------------------------
# small Tk helpers
# ---------------------------------------------------------------------------

def _center_window(win, w, h):
    sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
    w, h = min(w, sw - 40), min(h, sh - 80)
    win.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 2 - 20)}")


def _elide(text, font, max_w):
    if font.measure(text) <= max_w:
        return text
    while text and font.measure(text + "…") > max_w:
        text = text[:-1]
    return text + "…"


def _plural(n, word):
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


# ---------------------------------------------------------------------------
# command line
# ---------------------------------------------------------------------------

def _resolve_cli_path(raw):
    """Turn a CLI argument into a plain filesystem path, tolerating a
    file:// URI (some launchers pass those instead of a bare path)."""
    if raw.startswith("file://"):
        path = unquote(urlparse(raw).path)
        # file:///C:/x -> /C:/x on Windows
        if os.name == "nt" and re.match(r"^/[A-Za-z]:", path):
            path = path[1:]
        return path
    return raw


def parse_cli_args(argv):
    """Work out what to show from command-line arguments, so the app can be
    used as an "Open With" / double-click handler for image files, or
    launched directly on a folder.

    - One image file -> its whole folder, starting on that image.
    - Several image files -> exactly that set.
    - Folder(s) -> everything inside them.

    Returns a dict {folders, files, start} or None if nothing usable.
    """
    paths = [os.path.abspath(_resolve_cli_path(a)) for a in argv if a]
    paths = [p for p in paths if os.path.exists(p)]
    image_files = [p for p in paths if os.path.isfile(p) and is_image(p)]
    dirs = [p for p in paths if os.path.isdir(p)]

    if len(image_files) == 1 and not dirs:
        return {"folders": [os.path.dirname(image_files[0])], "files": [], "start": image_files[0]}
    if image_files or dirs:
        return {"folders": dirs, "files": image_files, "start": None}
    return None


# ---------------------------------------------------------------------------
# setup window
# ---------------------------------------------------------------------------

TILE_W, TILE_H = 188, 172
COVER_SIZE = (172, 112)
TILE_GAP = 14


def folder_summary(folder, recursive):
    """(photo count, cover thumbnail) for a folder. Runs in the background."""
    images = scan_images([folder], recursive=recursive)
    cover = None
    if images:
        direct = [p for p in images if _same_path(os.path.dirname(p), folder)]
        pool = direct or images
        pool.sort(key=lambda p: _natural_key(os.path.basename(p)))
        for path in pool[:5]:
            try:
                cover = make_thumbnail(path, COVER_SIZE, radius=8)
                break
            except Exception:
                continue
    return len(images), cover


class FolderTile(tk.Canvas):
    def __init__(self, parent, folder, on_open, on_remove):
        super().__init__(parent, width=TILE_W, height=TILE_H, bg=BG, highlightthickness=0, bd=0,
                         cursor="hand2")
        self.folder, self.on_open, self.on_remove = folder, on_open, on_remove
        self.count = None
        self.photo = None
        self.hover = False
        self.bind("<Enter>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))
        self.bind("<ButtonRelease-1>", self._on_click)
        self._draw()

    def set_info(self, count, cover_pil):
        self.count = count
        self.photo = ImageTk.PhotoImage(cover_pil) if cover_pil is not None else None
        self._draw()

    def reset_info(self):
        self.count = None
        self._draw()

    def _set_hover(self, value):
        self.hover = value
        self._draw()

    def _remove_box(self):
        return (TILE_W - 38, 14, TILE_W - 14, 38)

    def _on_click(self, event):
        x0, y0, x1, y1 = self._remove_box()
        if x0 <= event.x <= x1 and y0 <= event.y <= y1:
            self.on_remove(self.folder)
        elif 0 <= event.x <= TILE_W and 0 <= event.y <= TILE_H:
            self.on_open(self.folder)

    def _draw(self):
        self.delete("all")
        round_rect(self, 0, 0, TILE_W, TILE_H, 12, fill=SURFACE_HI if self.hover else SURFACE,
                   outline=SURFACE_HI if self.hover else SURFACE)
        cx0, cy0 = 8, 8
        if self.photo is not None:
            self.create_image(cx0, cy0, image=self.photo, anchor="nw")
        else:
            round_rect(self, cx0, cy0, cx0 + COVER_SIZE[0], cy0 + COVER_SIZE[1], 8, fill=CHIP, outline=CHIP)
            self.create_text(cx0 + COVER_SIZE[0] / 2, cy0 + COVER_SIZE[1] / 2,
                             text="…" if self.count is None else "No photos", fill=FAINT, font=FONTS["body"])
        name = os.path.basename(os.path.normpath(self.folder)) or self.folder
        self.create_text(14, cy0 + COVER_SIZE[1] + 12, anchor="nw", fill=TEXT, font=FONTS["bold"],
                         text=_elide(name, FONTS["bold"], TILE_W - 28))
        detail = "Counting…" if self.count is None else _plural(self.count, "photo")
        self.create_text(14, cy0 + COVER_SIZE[1] + 32, anchor="nw", fill=MUTED, font=FONTS["small"],
                         text=detail)
        if self.hover:
            x0, y0, x1, y1 = self._remove_box()
            self.create_oval(x0, y0, x1, y1, fill=CHIP, outline=BORDER)
            icon_close(self, (x0 + x1) / 2, (y0 + y1) / 2, TEXT)


class AddTile(tk.Canvas):
    def __init__(self, parent, command):
        super().__init__(parent, width=TILE_W, height=TILE_H, bg=BG, highlightthickness=0, bd=0,
                         cursor="hand2")
        self.command = command
        self.hover = False
        self.bind("<Enter>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))
        self.bind("<ButtonRelease-1>", lambda e: self.command())
        self._draw()

    def _set_hover(self, value):
        self.hover = value
        self._draw()

    def _draw(self):
        self.delete("all")
        fill = SURFACE if self.hover else BG
        round_rect(self, 2, 2, TILE_W - 2, TILE_H - 2, 12, fill=fill, outline=FAINT, dash=(4, 4))
        cx, cy = TILE_W / 2, TILE_H / 2 - 12
        self.create_oval(cx - 18, cy - 18, cx + 18, cy + 18, fill=CHIP, outline=BORDER)
        icon_plus(self, cx, cy, ACCENT)
        self.create_text(cx, cy + 36, text="Add folder", fill=TEXT, font=FONTS["bold"])


class SetupWindow:
    """The launcher window: folders as cover tiles, options, Play / Browse."""

    def __init__(self, root):
        self.root = root
        root.title(APP_NAME)
        root.configure(bg=BG)
        _center_window(root, 860, 640)
        root.minsize(640, 480)
        dark_title_bar(root)

        cfg = load_config()
        self.folders = [f for f in cfg["folders"]]
        self.order_var = tk.StringVar(value=cfg["order"])
        self.subfolders_var = tk.BooleanVar(value=cfg["include_subfolders"])
        self.interval_var = tk.IntVar(value=cfg["interval"])
        self.captions_var = tk.BooleanVar(value=cfg["show_captions"])

        self.jobs = BackgroundJobs(root)
        self._gen = 0
        self._tiles = {}
        self._cols = 0

        # header
        header = tk.Frame(root, bg=BG)
        header.pack(fill=tk.X, padx=28, pady=(24, 12))
        tk.Label(header, text="Your folders", font=FONTS["title"], bg=BG, fg=TEXT).pack(anchor="w")
        self.summary_var = tk.StringVar()
        tk.Label(header, textvariable=self.summary_var, font=FONTS["body"], bg=BG, fg=MUTED).pack(anchor="w")

        # footer (packed before the grid so it always stays visible)
        footer = tk.Frame(root, bg=BG)
        footer.pack(side=tk.BOTTOM, fill=tk.X, padx=28, pady=(6, 22))
        PillButton(footer, text="Play", icon=icon_play, kind="primary", command=self.start_slideshow,
                   height=40, padx=22, font=FONTS["bold"]).pack(side=tk.RIGHT)
        PillButton(footer, text="Browse", icon=icon_grid, command=self.open_viewer,
                   height=40, padx=18).pack(side=tk.RIGHT, padx=(0, 10))
        tk.Label(footer, text="Click a folder to browse it  ·  Esc closes windows",
                 font=FONTS["small"], bg=BG, fg=FAINT).pack(side=tk.LEFT)

        opts = tk.Frame(root, bg=BG)
        opts.pack(side=tk.BOTTOM, fill=tk.X, padx=28, pady=(14, 8))
        self.order_btn = PillButton(opts, text="", trailing=icon_chevron_down, command=self._order_menu)
        self.order_btn.pack(side=tk.LEFT)
        Toggle(opts, "Include subfolders", self.subfolders_var,
               command=self._on_subfolders_change).pack(side=tk.LEFT, padx=(20, 0))
        Toggle(opts, "Captions", self.captions_var, command=self._save).pack(side=tk.LEFT, padx=(16, 0))
        Stepper(opts, "Interval", self.interval_var, command=self._save).pack(side=tk.RIGHT)
        tk.Frame(root, bg=BORDER, height=1).pack(side=tk.BOTTOM, fill=tk.X, padx=28)

        # scrollable tile grid
        self.grid_canvas = tk.Canvas(root, bg=BG, highlightthickness=0, bd=0)
        self.grid_canvas.pack(fill=tk.BOTH, expand=True, padx=(21, 21))
        self.grid_frame = tk.Frame(self.grid_canvas, bg=BG)
        self.grid_canvas.create_window(0, 0, window=self.grid_frame, anchor="nw")
        self.grid_frame.bind("<Configure>", lambda e: self.grid_canvas.configure(
            scrollregion=self.grid_canvas.bbox("all")))
        self.grid_canvas.bind("<Configure>", lambda e: self._layout())
        root.bind_all("<MouseWheel>", self._on_wheel)
        root.bind_all("<Button-4>", lambda e: self._scroll(-1))
        root.bind_all("<Button-5>", lambda e: self._scroll(1))
        root.bind("<Return>", lambda e: self.start_slideshow())

        self._refresh_order_button()
        self._rebuild_tiles()

    # -- tiles -------------------------------------------------------------

    def _rebuild_tiles(self):
        for child in self.grid_frame.winfo_children():
            child.destroy()
        self._tiles = {}
        for folder in self.folders:
            self._tiles[folder] = FolderTile(self.grid_frame, folder, self._open_folder, self.remove_folder)
        self._add_tile = AddTile(self.grid_frame, self.add_folder)
        self._cols = 0
        self._layout()
        self._load_infos()

    def _layout(self):
        width = max(self.grid_canvas.winfo_width(), TILE_W)
        cols = max(1, (width + TILE_GAP) // (TILE_W + TILE_GAP))
        widgets = list(self._tiles.values()) + [self._add_tile]
        for i, w in enumerate(widgets):
            w.grid(row=i // cols, column=i % cols, padx=TILE_GAP // 2, pady=TILE_GAP // 2, sticky="nw")
        self._cols = cols

    def _load_infos(self):
        self._gen += 1
        gen, recursive = self._gen, bool(self.subfolders_var.get())
        for folder, tile in self._tiles.items():
            tile.reset_info()
            self.jobs.submit(folder_summary,
                             lambda res, f=folder, g=gen: self._on_info(f, g, res),
                             folder, recursive)
        self._update_summary()

    def _on_info(self, folder, gen, result):
        tile = self._tiles.get(folder)
        if gen != self._gen or tile is None or not tile.winfo_exists():
            return
        count, cover = result if result else (0, None)
        tile.set_info(count, cover)
        self._update_summary()

    def _update_summary(self):
        n = len(self.folders)
        if not n:
            self.summary_var.set("Add a folder of pictures to get started.")
            return
        counts = [t.count for t in self._tiles.values()]
        if any(c is None for c in counts):
            self.summary_var.set(f"{_plural(n, 'folder')}  ·  counting photos…")
        else:
            self.summary_var.set(f"{_plural(n, 'folder')}  ·  {_plural(sum(counts), 'photo')}")

    def _on_wheel(self, event):
        if event.widget.winfo_toplevel() is self.root:
            self._scroll(-1 if event.delta > 0 else 1)

    def _scroll(self, direction):
        if self.grid_frame.winfo_height() > self.grid_canvas.winfo_height():
            self.grid_canvas.yview_scroll(direction, "units")

    # -- folder management --------------------------------------------------

    def add_folder(self):
        folder = filedialog.askdirectory(title="Choose a folder with pictures", parent=self.root)
        if not folder:
            return
        folder = os.path.normpath(folder)
        if any(_same_path(folder, f) for f in self.folders):
            return
        self.folders.append(folder)
        self._save()
        tile = FolderTile(self.grid_frame, folder, self._open_folder, self.remove_folder)
        self._tiles[folder] = tile
        self._layout()
        gen = self._gen
        self.jobs.submit(folder_summary, lambda res: self._on_info(folder, gen, res),
                         folder, bool(self.subfolders_var.get()))
        self._update_summary()

    def remove_folder(self, folder):
        if folder in self.folders:
            self.folders.remove(folder)
        tile = self._tiles.pop(folder, None)
        if tile:
            tile.destroy()
        self._save()
        self._layout()
        self._update_summary()

    # -- options --------------------------------------------------------------

    def _refresh_order_button(self):
        self.order_btn.set_text(_order_label(self.order_var.get()))

    def _order_menu(self):
        menu = dark_menu(self.root)
        for label, key in ORDER_OPTIONS:
            menu.add_radiobutton(label=label, value=key, variable=self.order_var,
                                 command=lambda: (self._refresh_order_button(), self._save()))
        x = self.order_btn.winfo_rootx()
        y = self.order_btn.winfo_rooty() + self.order_btn.winfo_height() + 4
        menu.tk_popup(x, y)

    def _on_subfolders_change(self):
        self._save()
        self._load_infos()

    def _save(self):
        update_config(
            folders=list(self.folders),
            order=self.order_var.get(),
            include_subfolders=bool(self.subfolders_var.get()),
            interval=_parse_interval(self.interval_var.get()),
            show_captions=bool(self.captions_var.get()),
        )

    # -- actions --------------------------------------------------------------

    def _collect(self):
        """Scan + order the images. Returns the list, or None after warning."""
        if not self.folders:
            messagebox.showwarning(APP_NAME, "Add at least one folder first.", parent=self.root)
            return None
        self._save()
        self.root.config(cursor="watch")
        self.root.update_idletasks()
        try:
            images = scan_images(self.folders, recursive=bool(self.subfolders_var.get()))
            if images:
                order_images(images, self.order_var.get())
        finally:
            self.root.config(cursor="")
        if not images:
            hint = "" if self.subfolders_var.get() else (
                "\n\nTip: switch on \"Include subfolders\" if your pictures are in subfolders.")
            messagebox.showwarning(APP_NAME, "No supported image files were found in these folders." + hint,
                                   parent=self.root)
            return None
        return images

    def start_slideshow(self):
        images = self._collect()
        if images is None:
            return
        self.root.withdraw()
        SlideshowWindow(
            self.root,
            images,
            interval=_parse_interval(self.interval_var.get()),
            show_captions=bool(self.captions_var.get()),
            order=self.order_var.get(),
            on_close=self._on_child_close,
        )

    def open_viewer(self, folders=None):
        folders = folders or list(self.folders)
        if not folders:
            messagebox.showwarning(APP_NAME, "Add at least one folder first.", parent=self.root)
            return
        self._save()
        self.root.withdraw()
        ViewerWindow(self.root, folders=folders, include_subfolders_key="include_subfolders",
                     on_close=self._on_child_close)

    def _open_folder(self, folder):
        self.open_viewer([folder])

    def _on_child_close(self, *_args):
        # Options may have been changed from the viewer — reflect them here.
        cfg = load_config()
        subfolders_changed = bool(cfg["include_subfolders"]) != bool(self.subfolders_var.get())
        self.order_var.set(cfg["order"])
        self.subfolders_var.set(cfg["include_subfolders"])
        self.interval_var.set(cfg["interval"])
        self.captions_var.set(cfg["show_captions"])
        self._refresh_order_button()
        self.root.deiconify()
        if subfolders_changed:
            self._load_infos()


# ---------------------------------------------------------------------------
# windowed viewer
# ---------------------------------------------------------------------------

class ViewerWindow:
    """A normal (non-fullscreen) window showing one picture at a time, with
    a floating control bar and a filmstrip of thumbnails."""

    THUMB = (84, 56)
    STRIP_H = 80
    THUMB_CACHE = 400

    def __init__(self, root, folders, files=None, start_path=None,
                 include_subfolders_key="viewer_include_subfolders", on_close=None):
        self.root = root
        self.folders = list(folders or [])
        self.files = list(files or [])
        self.subfolders_key = include_subfolders_key
        self.on_close = on_close
        self.images = []
        self.index = 0
        self._current_pil = None
        self._tk_image = None
        self._resize_job = None
        self._strip_job = None
        self._hide_job = None
        self._cache = {}
        self._cache_lock = threading.Lock()
        self._thumbs = OrderedDict()
        self._thumb_pending = set()
        self._strip_wanted = set()
        self._slideshow_open = False
        self._closed = False

        cfg = load_config()
        self.order_var = tk.StringVar(value=cfg["order"])
        self.subfolders_var = tk.BooleanVar(value=bool(cfg.get(self.subfolders_key, False)))
        self.interval_var = tk.IntVar(value=cfg["interval"])
        self.captions_var = tk.BooleanVar(value=cfg["show_captions"])
        self.filmstrip_var = tk.BooleanVar(value=cfg.get("show_filmstrip", True))

        self.win = tk.Toplevel(root)
        self.win.title(APP_NAME)
        self.win.configure(bg=VIEWER_BG)
        sw, sh = self.win.winfo_screenwidth(), self.win.winfo_screenheight()
        _center_window(self.win, int(min(sw * 0.7, sh * 1.6)), int(sh * 0.78))
        self.win.minsize(640, 440)
        dark_title_bar(self.win)
        self.jobs = BackgroundJobs(self.win)

        self.strip = tk.Canvas(self.win, bg=BG, height=self.STRIP_H, highlightthickness=0, bd=0)
        self.canvas = tk.Canvas(self.win, bg=VIEWER_BG, highlightthickness=0, bd=0)
        if self.filmstrip_var.get():
            self.strip.pack(side=tk.BOTTOM, fill=tk.X)
        self.canvas.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self.image_item = self.canvas.create_image(0, 0, anchor=tk.CENTER)
        self.message_item = self.canvas.create_text(0, 0, text="", fill=MUTED, font=FONTS["big"])

        self.bar = CanvasPillBar(self.canvas)
        self.bar.add("prev", icon=icon_prev, command=self.prev_image)
        self.bar.add("count", text="0 / 0", min_w=84)
        self.bar.add("next", icon=icon_next, command=self.next_image)
        self.bar.add("play", icon=icon_play, text="Play", accent=True, command=self.start_slideshow, min_w=86)
        self.bar.add("more", icon=icon_dots, command=self._open_menu)

        w = self.win
        w.bind("<Right>", lambda e: self.next_image())
        w.bind("<Left>", lambda e: self.prev_image())
        w.bind("<Next>", lambda e: self.next_image())    # Page Down
        w.bind("<Prior>", lambda e: self.prev_image())   # Page Up
        w.bind("<Home>", lambda e: self.show(0))
        w.bind("<End>", lambda e: self.show(len(self.images) - 1))
        w.bind("<F5>", lambda e: self.start_slideshow())
        w.bind("<Return>", lambda e: self.start_slideshow())
        w.bind("<space>", lambda e: self.start_slideshow())
        w.bind("<Escape>", lambda e: self.close())
        w.bind("<Key-f>", lambda e: self._toggle_filmstrip(flip=True))
        self.canvas.bind("<Double-Button-1>", lambda e: self.start_slideshow())
        self.canvas.bind("<Motion>", self._on_activity)
        for widget in (self.canvas, self.strip):
            widget.bind("<MouseWheel>", self._on_wheel)          # Windows / macOS
            widget.bind("<Button-4>", lambda e: self.prev_image())  # Linux
            widget.bind("<Button-5>", lambda e: self.next_image())
        self.canvas.bind("<Configure>", self._on_resize)
        self.strip.bind("<Configure>", lambda e: self._schedule_strip())
        w.protocol("WM_DELETE_WINDOW", self.close)

        self.win.update_idletasks()
        self._reload(keep_path=start_path)
        self._on_activity()
        self.win.focus_force()

    # -- list building ---------------------------------------------------------

    def _collect(self):
        images = list(self.files)
        if self.folders:
            known = {os.path.normcase(p) for p in images}
            for p in scan_images(self.folders, recursive=self.subfolders_var.get()):
                if os.path.normcase(p) not in known:
                    images.append(p)
        return images

    def _reload(self, keep_path=None):
        self.win.config(cursor="watch")
        self._message("Loading pictures…")
        self.win.update_idletasks()
        try:
            images = self._collect()
            if keep_path and _index_of(images, keep_path) < 0 and os.path.isfile(keep_path):
                images.append(os.path.abspath(keep_path))
            self.images = images
            self._apply_order(keep_path)
        finally:
            self.win.config(cursor="")

    def _apply_order(self, keep_path=None):
        order = self.order_var.get()
        order_images(self.images, order)
        idx = _index_of(self.images, keep_path)
        if order == "random" and idx > 0:
            # Keep the shuffle, but put the picture you're looking at first.
            self.images.insert(0, self.images.pop(idx))
            idx = 0
        with self._cache_lock:
            self._cache.clear()
        self.show(max(idx, 0))

    def _current_path(self):
        if 0 <= self.index < len(self.images):
            return self.images[self.index]
        return None

    # -- menu & options --------------------------------------------------------

    def _open_menu(self):
        menu = dark_menu(self.win)
        order_menu = dark_menu(menu)
        for label, key in ORDER_OPTIONS:
            order_menu.add_radiobutton(label=label, value=key, variable=self.order_var,
                                       command=self._on_order_change)
        menu.add_cascade(label="Order", menu=order_menu)
        menu.add_checkbutton(label="Include subfolders", variable=self.subfolders_var,
                             command=self._on_subfolders_change,
                             state=tk.NORMAL if self.folders else tk.DISABLED)
        menu.add_separator()
        interval_menu = dark_menu(menu)
        choices = sorted(set(INTERVAL_CHOICES) | {self.interval_var.get()})
        for sec in choices:
            interval_menu.add_radiobutton(label=f"{sec} seconds", value=sec, variable=self.interval_var,
                                          command=self._save_options)
        menu.add_cascade(label="Slideshow interval", menu=interval_menu)
        menu.add_checkbutton(label="Captions in slideshow", variable=self.captions_var,
                             command=self._save_options)
        menu.add_checkbutton(label="Show filmstrip   F", variable=self.filmstrip_var,
                             command=self._toggle_filmstrip)
        menu.add_separator()
        menu.add_command(label="Close   Esc", command=self.close)
        x, y = self.win.winfo_pointerxy()
        menu.tk_popup(x, y)

    def _save_options(self):
        update_config(interval=_parse_interval(self.interval_var.get()),
                      show_captions=bool(self.captions_var.get()),
                      show_filmstrip=bool(self.filmstrip_var.get()))

    def _on_order_change(self):
        update_config(order=self.order_var.get())
        self._apply_order(self._current_path())

    def _on_subfolders_change(self):
        update_config(**{self.subfolders_key: bool(self.subfolders_var.get())})
        self._reload(self._current_path())

    def _toggle_filmstrip(self, flip=False):
        if flip:
            self.filmstrip_var.set(not self.filmstrip_var.get())
        if self.filmstrip_var.get():
            self.strip.pack(side=tk.BOTTOM, fill=tk.X, before=self.canvas)
            self._schedule_strip()
        else:
            self.strip.pack_forget()
        self._save_options()

    # -- display ---------------------------------------------------------------

    def _canvas_size(self):
        w, h = self.canvas.winfo_width(), self.canvas.winfo_height()
        if w <= 10 or h <= 10:
            w, h = self.win.winfo_width(), self.win.winfo_height() - self.STRIP_H
        return max(w, 50), max(h, 50)

    def _target(self):
        return (self.win.winfo_screenwidth(), self.win.winfo_screenheight())

    def _message(self, text):
        w, h = self._canvas_size()
        self.canvas.coords(self.message_item, w // 2, h // 2)
        self.canvas.itemconfig(self.message_item, text=text)

    def show(self, index):
        if not self.images:
            self._current_pil = None
            self._tk_image = None
            self.canvas.itemconfig(self.image_item, image="")
            self._message("No pictures here")
            self.bar.update("count", text="0 / 0")
            self.canvas.delete("info")
            self.win.title(APP_NAME)
            self._draw_strip()
            return
        self.index = index % len(self.images)
        path = self.images[self.index]
        with self._cache_lock:
            pil = self._cache.get(path)
        if pil is None:
            try:
                pil = load_image(path, self._target())
            except Exception as exc:
                print(f"[slideshow-presenter] could not read '{path}': {exc}", file=sys.stderr)
                pil = None
        self._current_pil = pil
        if pil is None:
            self.canvas.itemconfig(self.image_item, image="")
            self._tk_image = None
            self._message(f"Can't open {os.path.basename(path)}")
        else:
            self._message("")
            self._render()

        self.bar.update("count", text=f"{self.index + 1} / {len(self.images)}")
        self._draw_overlays()
        self.win.title(f"{os.path.basename(path)} — {APP_NAME}")
        self._draw_strip()
        self._prefetch_neighbours()

    def _render(self):
        if self._current_pil is None:
            return
        w, h = self._canvas_size()
        img = self._current_pil.copy()
        img.thumbnail((w, h), Image.LANCZOS)
        self._tk_image = ImageTk.PhotoImage(img)
        self.canvas.coords(self.image_item, w // 2, h // 2)
        self.canvas.itemconfig(self.image_item, image=self._tk_image)

    def _draw_overlays(self):
        w, h = self._canvas_size()
        self.bar.place(w / 2, h - 18)
        path = self._current_path()
        if path:
            folder = os.path.basename(os.path.dirname(path)) or os.path.dirname(path)
            name = _elide(os.path.basename(path), FONTS["bold"], max(120, w // 2))
            draw_chip_text(self.canvas, 16, 16, [(name, FONTS["bold"], TEXT), (folder, FONTS["body"], MUTED)],
                           "info")
            self.canvas.itemconfigure("info", state="normal" if self.bar.visible else "hidden")

    def _prefetch_neighbours(self):
        if len(self.images) < 2:
            return
        n = len(self.images)
        wanted = {self.images[(self.index + d) % n] for d in (-1, 0, 1)}
        with self._cache_lock:
            for p in list(self._cache):
                if p not in wanted:
                    del self._cache[p]
            missing = [p for p in wanted if p not in self._cache]
        target = self._target()

        def worker(paths):
            for p in paths:
                try:
                    img = load_image(p, target)
                except Exception:
                    continue
                with self._cache_lock:
                    self._cache[p] = img

        if missing:
            threading.Thread(target=worker, args=(missing,), daemon=True).start()

    # -- filmstrip -------------------------------------------------------------

    def _schedule_strip(self):
        if self._strip_job is None and not self._closed:
            self._strip_job = self.win.after_idle(self._draw_strip)

    def _draw_strip(self):
        self._strip_job = None
        c = self.strip
        c.delete("all")
        if not self.filmstrip_var.get() or not self.images:
            return
        width = c.winfo_width()
        if width <= 10:
            return
        tw, th = self.THUMB
        step = tw + 8
        cy = self.STRIP_H / 2
        span = int(width / 2 / step) + 1
        wanted = set()
        for d in range(-span, span + 1):
            i = self.index + d
            if not 0 <= i < len(self.images):
                continue
            path = self.images[i]
            wanted.add(path)
            x = width / 2 + d * step
            tag = f"thumb{i}"
            photo = self._thumbs.get(path)
            if photo is not None:
                self._thumbs.move_to_end(path)
                c.create_image(x, cy, image=photo, tags=(tag,))
            else:
                round_rect(c, x - tw / 2, cy - th / 2, x + tw / 2, cy + th / 2, 6,
                           fill=SURFACE, outline=SURFACE, tags=(tag,))
                self._request_thumb(path)
            if d == 0:
                round_rect(c, x - tw / 2 - 4, cy - th / 2 - 4, x + tw / 2 + 4, cy + th / 2 + 4, 9,
                           fill="", outline=ACCENT, width=2)
            c.tag_bind(tag, "<ButtonRelease-1>", lambda e, i=i: self.show(i))
        self._strip_wanted = wanted
        c.config(cursor="hand2")

    def _request_thumb(self, path):
        if path in self._thumb_pending:
            return
        self._thumb_pending.add(path)

        def work(p):
            if p not in self._strip_wanted:
                return None  # scrolled away before we got to it
            return make_thumbnail(p, self.THUMB, radius=6)

        self.jobs.submit(work, lambda img, p=path: self._on_thumb(p, img), path)

    def _on_thumb(self, path, img):
        self._thumb_pending.discard(path)
        if self._closed or img is None:
            return
        self._thumbs[path] = ImageTk.PhotoImage(img)
        while len(self._thumbs) > self.THUMB_CACHE:
            self._thumbs.popitem(last=False)
        self._schedule_strip()

    # -- overlay auto-hide -------------------------------------------------------

    def _on_activity(self, _event=None):
        if not self.bar.visible:
            self.bar.show()
            self.canvas.itemconfigure("info", state="normal")
        if self._hide_job:
            self.win.after_cancel(self._hide_job)
        self._hide_job = self.win.after(CONTROLS_HIDE_DELAY_MS, self._hide_overlay)

    def _hide_overlay(self):
        self._hide_job = None
        px = self.canvas.winfo_pointerx() - self.canvas.winfo_rootx()
        py = self.canvas.winfo_pointery() - self.canvas.winfo_rooty()
        if self.bar.contains(px, py):
            self._hide_job = self.win.after(CONTROLS_HIDE_DELAY_MS, self._hide_overlay)
            return
        self.bar.hide()
        self.canvas.itemconfigure("info", state="hidden")

    # -- events -------------------------------------------------------------------

    def _on_resize(self, _event=None):
        if self._resize_job:
            self.win.after_cancel(self._resize_job)
        self._resize_job = self.win.after(80, self._after_resize)

    def _after_resize(self):
        self._resize_job = None
        self._render()
        self._message(self.canvas.itemcget(self.message_item, "text"))
        self._draw_overlays()

    def _on_wheel(self, event):
        if event.delta > 0:
            self.prev_image()
        elif event.delta < 0:
            self.next_image()

    # -- navigation ------------------------------------------------------------

    def next_image(self):
        if self.images:
            self.show(self.index + 1)

    def prev_image(self):
        if self.images:
            self.show(self.index - 1)

    def start_slideshow(self):
        if not self.images or self._slideshow_open:
            return
        self._save_options()
        self._slideshow_open = True
        self.win.withdraw()
        SlideshowWindow(
            self.root,
            list(self.images),
            interval=_parse_interval(self.interval_var.get()),
            show_captions=bool(self.captions_var.get()),
            order=self.order_var.get(),
            on_close=self._on_slideshow_close,
            start_index=self.index,
        )

    def _on_slideshow_close(self, last_path=None):
        self._slideshow_open = False
        cfg = load_config()
        self.interval_var.set(cfg["interval"])  # may have been changed with +/-
        self.win.deiconify()
        self.win.focus_force()
        idx = _index_of(self.images, last_path)
        self.show(idx if idx >= 0 else self.index)
        self._on_activity()

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._save_options()
        self.jobs.stop()
        for job in (self._hide_job, self._resize_job, self._strip_job):
            if job:
                try:
                    self.win.after_cancel(job)
                except tk.TclError:
                    pass
        self.win.destroy()
        if self.on_close:
            self.on_close()


# ---------------------------------------------------------------------------
# fullscreen slideshow
# ---------------------------------------------------------------------------

class SlideshowWindow:
    """Fullscreen slideshow with a floating, auto-hiding control bar."""

    def __init__(self, parent, images, interval, show_captions, order, on_close, start_index=0):
        self.parent = parent
        self.images = images
        self.index = start_index if 0 <= start_index < len(images) else 0
        self.interval = interval
        self.show_captions = show_captions
        self.order = order
        self.on_close = on_close
        self.playing = True
        self._closed = False
        self._after_id = None
        self._hide_controls_id = None
        self._resize_job = None
        self._current_pil = None
        self._tk_image = None  # keep a reference so it isn't garbage-collected
        self._next_cache = {}  # index -> PIL Image, simple 1-ahead prefetch
        self._prefetch_lock = threading.Lock()

        self.win = tk.Toplevel(parent)
        self.win.title(APP_NAME)
        self.win.configure(bg="black")

        screen_w = self.win.winfo_screenwidth()
        screen_h = self.win.winfo_screenheight()
        # Set an explicit full-screen geometry *before* requesting the
        # -fullscreen attribute. Some window managers apply -fullscreen
        # asynchronously (or not at all under unusual/minimal WMs), which
        # otherwise leaves the window at Tk's small default size and any
        # image rendered at that size looks like it vanished on a black
        # background. Forcing geometry first makes this reliable everywhere.
        self.win.geometry(f"{screen_w}x{screen_h}+0+0")
        self.win.update_idletasks()
        try:
            self.win.attributes("-fullscreen", True)
        except tk.TclError:
            pass
        self.win.update_idletasks()
        self.win.update()
        self.win.focus_force()

        self.canvas = tk.Canvas(self.win, bg="black", highlightthickness=0, bd=0)
        self.canvas.pack(fill=tk.BOTH, expand=True)
        self.image_item = self.canvas.create_image(0, 0, anchor=tk.CENTER)

        self.bar = CanvasPillBar(self.canvas)
        self.bar.add("prev", icon=icon_prev, command=lambda: self.prev_image(manual=True))
        self.bar.add("play", icon=icon_pause, accent=True, command=self.toggle_play, min_w=52)
        self.bar.add("next", icon=icon_next, command=lambda: self.next_image(manual=True))
        self.bar.add("slower", icon=icon_minus, command=lambda: self.adjust_interval(-1))
        self.bar.add("interval", text=f"{self.interval} s", min_w=52)
        self.bar.add("faster", icon=icon_plus, command=lambda: self.adjust_interval(1))
        self.bar.add("count", text="", min_w=84, muted=True)
        self.bar.add("close", icon=icon_close, command=self.close)

        self.win.bind("<Escape>", lambda e: self.close())
        self.win.bind("<space>", lambda e: self.toggle_play())
        self.win.bind("<Right>", lambda e: self.next_image(manual=True))
        self.win.bind("<Left>", lambda e: self.prev_image(manual=True))
        self.win.bind("<Motion>", self._on_activity)
        self.win.bind("<Configure>", self._on_resize)
        self.win.protocol("WM_DELETE_WINDOW", self.close)

        self._show_current(initial=True)
        self._on_activity()
        self._schedule_advance()

    # -- image display -----------------------------------------------------

    def _size(self):
        w, h = self.win.winfo_width(), self.win.winfo_height()
        # Guard against a not-yet-realized/mis-sized window (seen on some
        # window managers) by falling back to the actual screen size.
        if w <= 10 or h <= 10:
            w, h = self.win.winfo_screenwidth(), self.win.winfo_screenheight()
        return w, h

    def _load_display_image(self, path):
        return load_image(path, (self.win.winfo_screenwidth(), self.win.winfo_screenheight()))

    def _fit_and_render(self, pil_img):
        self.win.update_idletasks()
        win_w, win_h = self._size()
        img_copy = pil_img.copy()
        img_copy.thumbnail((win_w, win_h), Image.LANCZOS)
        self._tk_image = ImageTk.PhotoImage(img_copy)
        self.canvas.coords(self.image_item, win_w // 2, win_h // 2)
        self.canvas.itemconfig(self.image_item, image=self._tk_image)
        self._draw_overlays()

    def _draw_overlays(self):
        w, h = self._size()
        self.bar.place(w / 2, h - 28)
        self.canvas.delete("caption")
        if self.show_captions and self.images:
            path = self.images[self.index]
            folder = os.path.basename(os.path.dirname(path)) or path
            draw_chip_text(self.canvas, 20, h - 20,
                           [(os.path.basename(path), FONTS["bold"], TEXT), (folder, FONTS["body"], MUTED)],
                           "caption", anchor="sw")
            # Keep the caption clear of the centered control bar.
            bb = self.canvas.bbox("caption")
            if bb and self.bar.bbox and bb[2] > self.bar.bbox[0] - 10:
                self.canvas.move("caption", 0, -(self.bar.H + 14))
        self.bar.redraw()

    def _show_current(self, initial=False):
        if not self.images:
            return
        path = self.images[self.index]
        try:
            with self._prefetch_lock:
                cached = self._next_cache.pop(self.index, None)
            pil_img = cached if cached is not None else self._load_display_image(path)
        except Exception as exc:
            # Skip unreadable/corrupt files, but log it so it's diagnosable
            # when run from a terminal instead of just silently vanishing.
            print(f"[slideshow-presenter] could not read '{path}': {exc}", file=sys.stderr)
            self._remove_current_and_advance()
            return

        self._current_pil = pil_img
        self.bar.update("count", text=f"{self.index + 1} / {len(self.images)}")
        self._fit_and_render(pil_img)
        self._prefetch_next()

    def _remove_current_and_advance(self):
        if 0 <= self.index < len(self.images):
            del self.images[self.index]
        with self._prefetch_lock:
            self._next_cache.clear()
        if not self.images:
            messagebox.showinfo(APP_NAME, "No more readable images.", parent=self.win)
            self.close()
            return
        if self.index >= len(self.images):
            self.index = 0
        self._show_current()

    def _prefetch_next(self):
        nxt = (self.index + 1) % len(self.images)
        if nxt in self._next_cache or nxt == self.index:
            return

        def worker(idx, path):
            try:
                img = self._load_display_image(path)
                with self._prefetch_lock:
                    self._next_cache[idx] = img
            except Exception:
                pass

        threading.Thread(target=worker, args=(nxt, self.images[nxt]), daemon=True).start()

    def _on_resize(self, event):
        # Debounce re-render on window/monitor resize
        if self._resize_job:
            self.win.after_cancel(self._resize_job)
        self._resize_job = self.win.after(150, self._rerender_current)

    def _rerender_current(self):
        self._resize_job = None
        if self._current_pil is not None:
            self._fit_and_render(self._current_pil)

    # -- navigation & playback ----------------------------------------------

    def next_image(self, manual=False):
        if not self.images:
            return
        self.index = (self.index + 1) % len(self.images)
        if self.index == 0:
            # Only random order gets reshuffled on loop; other orders stay
            # stable so it keeps playing in the same sequence.
            if self.order == "random":
                random.shuffle(self.images)
            with self._prefetch_lock:
                self._next_cache.clear()
        self._show_current()
        if manual:
            self._restart_timer()

    def prev_image(self, manual=False):
        if not self.images:
            return
        self.index = (self.index - 1) % len(self.images)
        with self._prefetch_lock:
            self._next_cache.clear()
        self._show_current()
        if manual:
            self._restart_timer()

    def toggle_play(self):
        self.playing = not self.playing
        self.bar.update("play", icon=icon_pause if self.playing else icon_play)
        if self.playing:
            self._schedule_advance()
        elif self._after_id:
            self.win.after_cancel(self._after_id)
            self._after_id = None

    def adjust_interval(self, delta):
        self.interval = max(1, self.interval + delta)
        self.bar.update("interval", text=f"{self.interval} s")
        update_config(interval=self.interval)
        if self.playing:
            self._restart_timer()

    def _schedule_advance(self):
        if self._after_id:
            self.win.after_cancel(self._after_id)
        self._after_id = self.win.after(self.interval * 1000, self._tick)

    def _restart_timer(self):
        if self.playing:
            self._schedule_advance()

    def _tick(self):
        if self.playing:
            self.next_image()
            if not self._closed:
                self._schedule_advance()

    # -- controls overlay auto-hide ------------------------------------------

    def _on_activity(self, _event=None):
        if not self.bar.visible:
            self.bar.show()
        try:
            self.canvas.config(cursor="")
        except tk.TclError:
            pass
        if self._hide_controls_id:
            self.win.after_cancel(self._hide_controls_id)
        self._hide_controls_id = self.win.after(CONTROLS_HIDE_DELAY_MS, self._hide_controls)

    def _hide_controls(self):
        self._hide_controls_id = None
        px = self.canvas.winfo_pointerx() - self.canvas.winfo_rootx()
        py = self.canvas.winfo_pointery() - self.canvas.winfo_rooty()
        if self.bar.contains(px, py):
            self._hide_controls_id = self.win.after(CONTROLS_HIDE_DELAY_MS, self._hide_controls)
            return
        self.bar.hide()
        try:
            self.canvas.config(cursor="none")
        except tk.TclError:
            pass

    def close(self):
        if self._closed:
            return
        self._closed = True
        for job in (self._after_id, self._hide_controls_id, self._resize_job):
            if job:
                try:
                    self.win.after_cancel(job)
                except tk.TclError:
                    pass
        last_path = self.images[self.index] if 0 <= self.index < len(self.images) else None
        self.win.destroy()
        self.on_close(last_path)


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------

def main():
    argv = sys.argv[1:]
    root = tk.Tk()
    init_fonts(root)

    if argv:
        # Launched via "Open With" / double-click / a shortcut on one or more
        # images (or a folder): open the windowed viewer on them. From there
        # the user can browse and start the slideshow manually.
        root.withdraw()
        target = parse_cli_args(argv)
        if not target:
            messagebox.showerror(APP_NAME, "No supported image files were found at the given path(s).")
            root.destroy()
            return
        ViewerWindow(root, folders=target["folders"], files=target["files"],
                     start_path=target["start"], on_close=root.destroy)
        root.mainloop()
        return

    SetupWindow(root)
    root.mainloop()


if __name__ == "__main__":
    main()

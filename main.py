#!/usr/bin/env python3
"""
Slideshow Presenter
--------------------
A lightweight photo viewer + slideshow app.

- Setup window: pick folders, choose the order, whether to include
  subfolders, interval and captions, then start a fullscreen slideshow or
  browse the pictures in a window.
- Viewer window: opened when the app is launched on a picture (e.g. via
  "Open With" / double-click). Shows that picture in a normal window, lets
  you step through the other pictures in the same folder, and start the
  fullscreen slideshow manually from whatever picture you are on.

Standard library + Pillow only (no heavyweight frameworks).
"""

import json
import os
import random
import re
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from urllib.parse import unquote, urlparse

try:
    from PIL import Image, ImageOps, ImageTk
except ImportError:
    print("Pillow is required. Install it with: pip3 install pillow")
    sys.exit(1)

APP_NAME = "Slideshow Presenter"
CONFIG_DIR = os.path.join(os.path.expanduser("~"), ".config", "slideshow-presenter")
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tiff", ".tif", ".webp"}

DEFAULT_INTERVAL = 5  # seconds
CONTROLS_HIDE_DELAY_MS = 2500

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
}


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


_EXIF_DATE_TAGS = (36867, 36868, 306)  # DateTimeOriginal, DateTimeDigitized, DateTime


def _date_taken(path):
    """EXIF 'date taken', falling back to modification time."""
    try:
        with Image.open(path) as im:
            exif = im.getexif()
            values = []
            try:
                sub = exif.get_ifd(0x8769)  # Exif sub-IFD
                values += [sub.get(36867), sub.get(36868)]
            except Exception:
                pass
            values.append(exif.get(306))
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


def _order_key(label):
    for lbl, k in ORDER_OPTIONS:
        if lbl == label:
            return k
    return DEFAULT_ORDER


def _same_path(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _index_of(images, path):
    if path is None:
        return -1
    for i, p in enumerate(images):
        if _same_path(p, path):
            return i
    return -1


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


# ---------------------------------------------------------------------------
# small Tk helpers
# ---------------------------------------------------------------------------

def _fit_and_center(win, min_w=480, min_h=320, pad_w=24, pad_h=24):
    """Size a Tk window to exactly fit its contents (plus a little padding)
    and center it on screen, so the user never has to manually resize it
    to see every control."""
    win.update_idletasks()
    req_w = win.winfo_reqwidth() + pad_w
    req_h = win.winfo_reqheight() + pad_h
    w = max(req_w, min_w)
    h = max(req_h, min_h)
    screen_w = win.winfo_screenwidth()
    screen_h = win.winfo_screenheight()
    x = max(0, (screen_w - w) // 2)
    y = max(0, (screen_h - h) // 2)
    win.geometry(f"{w}x{h}+{x}+{y}")
    win.minsize(w, h)


def _parse_interval(value):
    try:
        return max(1, int(float(value)))
    except (TypeError, ValueError):
        return DEFAULT_INTERVAL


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

class SetupWindow:
    """The launcher window: manage folders, set options, start or browse."""

    def __init__(self, root):
        self.root = root
        self.root.title(APP_NAME)

        self.config = load_config()

        main = ttk.Frame(root, padding=16)
        main.pack(fill=tk.BOTH, expand=True)

        ttk.Label(main, text=APP_NAME, font=("TkDefaultFont", 16, "bold")).pack(anchor="w")
        ttk.Label(
            main,
            text="Add one or more folders, then start the slideshow or browse the\n"
                 "pictures in a window. Images are shown in the order you choose below.",
            justify="left",
        ).pack(anchor="w", pady=(2, 12))

        list_frame = ttk.Frame(main)
        list_frame.pack(fill=tk.BOTH, expand=True)

        self.listbox = tk.Listbox(list_frame, selectmode=tk.EXTENDED, height=8, width=64)
        self.listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar = ttk.Scrollbar(list_frame, orient=tk.VERTICAL, command=self.listbox.yview)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.listbox.config(yscrollcommand=scrollbar.set)

        for folder in self.config["folders"]:
            self.listbox.insert(tk.END, folder)

        btn_row = ttk.Frame(main)
        btn_row.pack(fill=tk.X, pady=(8, 12))
        ttk.Button(btn_row, text="Add Folder…", command=self.add_folder).pack(side=tk.LEFT)
        ttk.Button(btn_row, text="Remove Selected", command=self.remove_selected).pack(side=tk.LEFT, padx=(8, 0))

        options = ttk.Frame(main)
        options.pack(fill=tk.X, pady=(0, 6))

        ttk.Label(options, text="Interval (seconds):").grid(row=0, column=0, sticky="w")
        self.interval_var = tk.StringVar(value=str(self.config.get("interval", DEFAULT_INTERVAL)))
        ttk.Spinbox(options, from_=1, to=3600, width=6, textvariable=self.interval_var).grid(
            row=0, column=1, sticky="w", padx=(6, 20)
        )

        ttk.Label(options, text="Order:").grid(row=0, column=2, sticky="w")
        self.order_var = tk.StringVar(value=_order_label(self.config.get("order", DEFAULT_ORDER)))
        ttk.Combobox(
            options,
            textvariable=self.order_var,
            values=[label for label, _key in ORDER_OPTIONS],
            state="readonly",
            width=28,
        ).grid(row=0, column=3, sticky="w", padx=(6, 0))

        self.subfolders_var = tk.BooleanVar(value=self.config.get("include_subfolders", True))
        ttk.Checkbutton(
            options, text="Include pictures from subfolders", variable=self.subfolders_var
        ).grid(row=1, column=0, columnspan=4, sticky="w", pady=(8, 0))

        self.captions_var = tk.BooleanVar(value=self.config.get("show_captions", True))
        ttk.Checkbutton(
            options, text="Show filename / folder captions", variable=self.captions_var
        ).grid(row=2, column=0, columnspan=4, sticky="w", pady=(4, 0))

        self.status_var = tk.StringVar(value="")
        ttk.Label(main, textvariable=self.status_var, foreground="#666").pack(anchor="w", pady=(10, 0))

        start_row = ttk.Frame(main)
        start_row.pack(fill=tk.X, pady=(12, 0))
        ttk.Button(start_row, text="Start Slideshow", command=self.start_slideshow).pack(side=tk.RIGHT)
        ttk.Button(start_row, text="Browse in Window", command=self.open_viewer).pack(
            side=tk.RIGHT, padx=(0, 8)
        )

        self._update_status()
        _fit_and_center(self.root)

    def _folders(self):
        return list(self.listbox.get(0, tk.END))

    def _update_status(self):
        n = len(self._folders())
        self.status_var.set(f"{n} folder(s) selected." if n else "No folders added yet.")

    def add_folder(self):
        folder = filedialog.askdirectory(title="Choose a folder with pictures")
        if folder and folder not in self._folders():
            self.listbox.insert(tk.END, folder)
        self._update_status()

    def remove_selected(self):
        for index in reversed(self.listbox.curselection()):
            self.listbox.delete(index)
        self._update_status()

    def _persist_config(self):
        interval = _parse_interval(self.interval_var.get())
        self.config = load_config()
        self.config["folders"] = self._folders()
        self.config["interval"] = interval
        self.config["show_captions"] = bool(self.captions_var.get())
        self.config["order"] = _order_key(self.order_var.get())
        self.config["include_subfolders"] = bool(self.subfolders_var.get())
        save_config(self.config)
        return interval

    def _collect(self):
        """Scan + order the images. Returns the list, or None after warning."""
        folders = self._folders()
        if not folders:
            messagebox.showwarning(APP_NAME, "Add at least one folder first.")
            return None
        self._persist_config()
        self.status_var.set("Scanning folders for images…")
        self.root.update_idletasks()
        images = scan_images(folders, recursive=self.config["include_subfolders"])
        if not images:
            hint = "" if self.config["include_subfolders"] else (
                "\n\nTip: tick \"Include pictures from subfolders\" if your pictures are in subfolders."
            )
            messagebox.showwarning(
                APP_NAME, "No supported image files were found in the selected folders." + hint
            )
            self._update_status()
            return None
        self.status_var.set(f"Sorting {len(images)} image(s)…")
        self.root.update_idletasks()
        order_images(images, self.config["order"])
        return images

    def start_slideshow(self):
        images = self._collect()
        if images is None:
            return
        self.root.withdraw()
        SlideshowWindow(
            self.root,
            images,
            interval=self.config["interval"],
            show_captions=self.config["show_captions"],
            order=self.config["order"],
            on_close=self._on_child_close,
        )

    def open_viewer(self):
        if not self._folders():
            messagebox.showwarning(APP_NAME, "Add at least one folder first.")
            return
        self._persist_config()
        self.root.withdraw()
        ViewerWindow(
            self.root,
            folders=self._folders(),
            include_subfolders_key="include_subfolders",
            on_close=self._on_child_close,
        )

    def _on_child_close(self, *_args):
        # Options may have been changed from the viewer — reflect them here.
        self.config = load_config()
        self.order_var.set(_order_label(self.config["order"]))
        self.subfolders_var.set(self.config["include_subfolders"])
        self.interval_var.set(str(self.config["interval"]))
        self.root.deiconify()
        self._update_status()


# ---------------------------------------------------------------------------
# windowed viewer
# ---------------------------------------------------------------------------

class ViewerWindow:
    """A normal (non-fullscreen) window showing one picture at a time.

    Step through the pictures with the arrow keys / buttons / mouse wheel,
    change the order or the subfolder option, and start the fullscreen
    slideshow from the current picture.
    """

    BG = "#1e1e1e"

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
        self._cache = {}
        self._cache_lock = threading.Lock()
        self._slideshow_open = False

        cfg = load_config()

        self.win = tk.Toplevel(root)
        self.win.title(APP_NAME)
        self.win.configure(bg=self.BG)
        sw, sh = self.win.winfo_screenwidth(), self.win.winfo_screenheight()
        w, h = int(sw * 0.7), int(sh * 0.75)
        self.win.geometry(f"{w}x{h}+{(sw - w) // 2}+{max(0, (sh - h) // 2 - 20)}")
        self.win.minsize(720, 480)

        # -- bottom toolbar (packed first so it never gets squeezed out) ----
        bar = ttk.Frame(self.win, padding=(10, 6))
        bar.pack(side=tk.BOTTOM, fill=tk.X)

        nav = ttk.Frame(bar)
        nav.pack(fill=tk.X)
        ttk.Button(nav, text="◀ Previous", command=self.prev_image).pack(side=tk.LEFT)
        ttk.Button(nav, text="Next ▶", command=self.next_image).pack(side=tk.LEFT, padx=(6, 0))
        self.info_var = tk.StringVar()
        ttk.Label(nav, textvariable=self.info_var).pack(side=tk.LEFT, padx=(14, 0), fill=tk.X, expand=True)
        ttk.Button(nav, text="▶ Start Slideshow (F5)", command=self.start_slideshow).pack(side=tk.RIGHT)

        opts = ttk.Frame(bar)
        opts.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(opts, text="Order:").pack(side=tk.LEFT)
        self.order_var = tk.StringVar(value=_order_label(cfg["order"]))
        order_combo = ttk.Combobox(
            opts, textvariable=self.order_var, values=[l for l, _k in ORDER_OPTIONS],
            state="readonly", width=28,
        )
        order_combo.pack(side=tk.LEFT, padx=(6, 16))
        order_combo.bind("<<ComboboxSelected>>", self._on_order_change)

        self.subfolders_var = tk.BooleanVar(value=bool(cfg.get(self.subfolders_key, False)))
        self.subfolders_check = ttk.Checkbutton(
            opts, text="Include subfolders", variable=self.subfolders_var,
            command=self._on_subfolders_change,
        )
        self.subfolders_check.pack(side=tk.LEFT, padx=(0, 16))
        if not self.folders:  # explicit set of files only: nothing to recurse into
            self.subfolders_check.state(["disabled"])

        ttk.Label(opts, text="Interval (s):").pack(side=tk.LEFT)
        self.interval_var = tk.StringVar(value=str(cfg["interval"]))
        ttk.Spinbox(opts, from_=1, to=3600, width=5, textvariable=self.interval_var).pack(
            side=tk.LEFT, padx=(6, 16)
        )
        self.captions_var = tk.BooleanVar(value=cfg.get("show_captions", True))
        ttk.Checkbutton(opts, text="Captions in slideshow", variable=self.captions_var).pack(side=tk.LEFT)

        # -- image area -----------------------------------------------------
        self.canvas = tk.Canvas(self.win, bg=self.BG, highlightthickness=0)
        self.canvas.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self.image_item = self.canvas.create_image(0, 0, anchor=tk.CENTER)
        self.message_item = self.canvas.create_text(
            0, 0, text="", fill="#bbbbbb", font=("TkDefaultFont", 12), anchor=tk.CENTER
        )

        # -- bindings ---------------------------------------------------------
        self.win.bind("<Right>", lambda e: self.next_image())
        self.win.bind("<Left>", lambda e: self.prev_image())
        self.win.bind("<Next>", lambda e: self.next_image())    # Page Down
        self.win.bind("<Prior>", lambda e: self.prev_image())   # Page Up
        self.win.bind("<Home>", lambda e: self.show(0))
        self.win.bind("<End>", lambda e: self.show(len(self.images) - 1))
        self.win.bind("<F5>", lambda e: self.start_slideshow())
        self.win.bind("<Return>", lambda e: self.start_slideshow())
        self.win.bind("<Escape>", lambda e: self.close())
        self.canvas.bind("<Double-Button-1>", lambda e: self.start_slideshow())
        self.canvas.bind("<MouseWheel>", self._on_wheel)          # Windows / macOS
        self.canvas.bind("<Button-4>", lambda e: self.prev_image())  # Linux
        self.canvas.bind("<Button-5>", lambda e: self.next_image())
        self.canvas.bind("<Configure>", self._on_resize)
        self.win.protocol("WM_DELETE_WINDOW", self.close)

        self.win.update_idletasks()
        self._reload(keep_path=start_path)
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
        self.info_var.set("Loading pictures…")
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
        order = _order_key(self.order_var.get())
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

    def _on_order_change(self, _event=None):
        update_config(order=_order_key(self.order_var.get()))
        self._apply_order(self._current_path())
        self.win.focus_set()

    def _on_subfolders_change(self):
        update_config(**{self.subfolders_key: bool(self.subfolders_var.get())})
        self._reload(self._current_path())
        self.win.focus_set()

    # -- display ---------------------------------------------------------------

    def _canvas_size(self):
        w, h = self.canvas.winfo_width(), self.canvas.winfo_height()
        if w <= 10 or h <= 10:
            w, h = self.win.winfo_width(), self.win.winfo_height() - 80
        return max(w, 50), max(h, 50)

    def _target(self):
        return (self.win.winfo_screenwidth(), self.win.winfo_screenheight())

    def show(self, index):
        if not self.images:
            self._current_pil = None
            self.canvas.itemconfig(self.image_item, image="")
            self._show_message("No pictures found here.")
            self.info_var.set("0 pictures")
            self.win.title(APP_NAME)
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
            self._show_message(f"Cannot open {os.path.basename(path)}")
        else:
            self._show_message("")
            self._render()

        name = os.path.basename(path)
        folder = os.path.dirname(path)
        self.info_var.set(f"{self.index + 1} / {len(self.images)}    {name}    —    {folder}")
        self.win.title(f"{name} — {APP_NAME}")
        self._prefetch_neighbours()

    def _show_message(self, text):
        w, h = self._canvas_size()
        self.canvas.coords(self.message_item, w // 2, h // 2)
        self.canvas.itemconfig(self.message_item, text=text)

    def _render(self):
        if self._current_pil is None:
            return
        w, h = self._canvas_size()
        img = self._current_pil.copy()
        img.thumbnail((w, h), Image.LANCZOS)
        self._tk_image = ImageTk.PhotoImage(img)
        self.canvas.coords(self.image_item, w // 2, h // 2)
        self.canvas.itemconfig(self.image_item, image=self._tk_image)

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

    def _on_resize(self, _event=None):
        if self._resize_job:
            self.win.after_cancel(self._resize_job)
        self._resize_job = self.win.after(100, self._after_resize)

    def _after_resize(self):
        self._resize_job = None
        self._render()
        self._show_message(self.canvas.itemcget(self.message_item, "text"))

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
        interval = _parse_interval(self.interval_var.get())
        update_config(interval=interval, show_captions=bool(self.captions_var.get()))
        self._slideshow_open = True
        self.win.withdraw()
        SlideshowWindow(
            self.root,
            list(self.images),
            interval=interval,
            show_captions=bool(self.captions_var.get()),
            order=_order_key(self.order_var.get()),
            on_close=self._on_slideshow_close,
            start_index=self.index,
        )

    def _on_slideshow_close(self, last_path=None):
        self._slideshow_open = False
        cfg = load_config()
        self.interval_var.set(str(cfg["interval"]))  # may have been changed with +/-
        self.win.deiconify()
        self.win.focus_force()
        idx = _index_of(self.images, last_path)
        self.show(idx if idx >= 0 else self.index)

    def close(self):
        update_config(interval=_parse_interval(self.interval_var.get()),
                      show_captions=bool(self.captions_var.get()))
        self.win.destroy()
        if self.on_close:
            self.on_close()


# ---------------------------------------------------------------------------
# fullscreen slideshow
# ---------------------------------------------------------------------------

class SlideshowWindow:
    """Fullscreen slideshow with playback controls and auto-hiding overlay."""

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

        self.canvas = tk.Canvas(self.win, bg="black", highlightthickness=0)
        self.canvas.pack(fill=tk.BOTH, expand=True)
        self.image_item = self.canvas.create_image(0, 0, anchor=tk.CENTER)

        self.caption_var = tk.StringVar()
        self.caption_label = tk.Label(
            self.win,
            textvariable=self.caption_var,
            bg="black",
            fg="white",
            font=("TkDefaultFont", 11),
            anchor="w",
        )

        # Controls overlay (auto-hides after inactivity)
        self.controls = tk.Frame(self.win, bg="#111111")
        self._build_controls()

        self.win.bind("<Escape>", lambda e: self.close())
        self.win.bind("<space>", lambda e: self.toggle_play())
        self.win.bind("<Right>", lambda e: self.next_image(manual=True))
        self.win.bind("<Left>", lambda e: self.prev_image(manual=True))
        self.win.bind("<Motion>", self._on_activity)
        self.win.bind("<Configure>", self._on_resize)
        self.win.protocol("WM_DELETE_WINDOW", self.close)

        self._resize_job = None
        self._show_current(initial=True)
        self._schedule_hide_controls()
        self._schedule_advance()

    def _build_controls(self):
        for child in self.controls.winfo_children():
            child.destroy()

        btn_opts = dict(bg="#111111", fg="white", activebackground="#333333",
                        activeforeground="white", bd=0, padx=10, pady=6,
                        font=("TkDefaultFont", 11))

        tk.Button(self.controls, text="⏮ Prev", command=lambda: self.prev_image(manual=True), **btn_opts).pack(side=tk.LEFT)
        self.play_btn = tk.Button(self.controls, text="⏸ Pause", command=self.toggle_play, **btn_opts)
        self.play_btn.pack(side=tk.LEFT)
        tk.Button(self.controls, text="Next ⏭", command=lambda: self.next_image(manual=True), **btn_opts).pack(side=tk.LEFT)

        tk.Label(self.controls, text="Interval:", bg="#111111", fg="white",
                 font=("TkDefaultFont", 11)).pack(side=tk.LEFT, padx=(20, 4))
        tk.Button(self.controls, text="−", command=lambda: self.adjust_interval(-1), **btn_opts).pack(side=tk.LEFT)
        self.interval_label = tk.Label(self.controls, text=f"{self.interval}s", bg="#111111",
                                       fg="white", width=4, font=("TkDefaultFont", 11))
        self.interval_label.pack(side=tk.LEFT)
        tk.Button(self.controls, text="+", command=lambda: self.adjust_interval(1), **btn_opts).pack(side=tk.LEFT)

        self.counter_label = tk.Label(self.controls, bg="#111111", fg="#aaaaaa",
                                      font=("TkDefaultFont", 10))
        self.counter_label.pack(side=tk.LEFT, padx=(20, 0))

        tk.Button(self.controls, text="Exit (Esc)", command=self.close, **btn_opts).pack(side=tk.RIGHT)

    # -- image display -----------------------------------------------------

    def _load_display_image(self, path):
        return load_image(path, (self.win.winfo_screenwidth(), self.win.winfo_screenheight()))

    def _fit_and_render(self, pil_img):
        self.win.update_idletasks()
        win_w = self.win.winfo_width()
        win_h = self.win.winfo_height()
        # Guard against a not-yet-realized/mis-sized window (seen on some
        # window managers) by falling back to the actual screen size.
        if win_w <= 10 or win_h <= 10:
            win_w = self.win.winfo_screenwidth()
            win_h = self.win.winfo_screenheight()
        img_copy = pil_img.copy()
        img_copy.thumbnail((win_w, win_h), Image.LANCZOS)
        self._tk_image = ImageTk.PhotoImage(img_copy)
        self.canvas.coords(self.image_item, win_w // 2, win_h // 2)
        self.canvas.itemconfig(self.image_item, image=self._tk_image)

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
        self._fit_and_render(pil_img)

        if self.show_captions:
            folder = os.path.basename(os.path.dirname(path)) or path
            self.caption_var.set(f"{os.path.basename(path)}   —   {folder}")
            self.caption_label.place(relx=0, rely=1.0, anchor="sw", x=12, y=-8)
        else:
            self.caption_label.place_forget()

        self.counter_label.config(text=f"{self.index + 1} / {len(self.images)}")
        self._prefetch_next()

    def _remove_current_and_advance(self):
        if 0 <= self.index < len(self.images):
            del self.images[self.index]
        with self._prefetch_lock:
            self._next_cache.clear()
        if not self.images:
            messagebox.showinfo(APP_NAME, "No more readable images.")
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
        if getattr(self, "_current_pil", None) is not None:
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
        self.play_btn.config(text="⏸ Pause" if self.playing else "▶ Play")
        if self.playing:
            self._schedule_advance()
        elif self._after_id:
            self.win.after_cancel(self._after_id)
            self._after_id = None

    def adjust_interval(self, delta):
        self.interval = max(1, self.interval + delta)
        self.interval_label.config(text=f"{self.interval}s")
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
        if not self.controls.winfo_ismapped():
            self.controls.place(relx=0.5, rely=1.0, anchor="s", y=-16)
        self._schedule_hide_controls()

    def _schedule_hide_controls(self):
        if self._hide_controls_id:
            self.win.after_cancel(self._hide_controls_id)
        self.controls.place(relx=0.5, rely=1.0, anchor="s", y=-16)
        self._hide_controls_id = self.win.after(CONTROLS_HIDE_DELAY_MS, self._hide_controls)

    def _hide_controls(self):
        self.controls.place_forget()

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

    if argv:
        # Launched via "Open With" / double-click / a shortcut on one or more
        # images (or a folder): open the windowed viewer on them. From there
        # the user can browse and start the slideshow manually.
        target = parse_cli_args(argv)
        root = tk.Tk()
        root.withdraw()
        if not target:
            messagebox.showerror(
                APP_NAME, "No supported image files were found at the given path(s)."
            )
            root.destroy()
            return

        ViewerWindow(
            root,
            folders=target["folders"],
            files=target["files"],
            start_path=target["start"],
            on_close=root.destroy,
        )
        root.mainloop()
        return

    root = tk.Tk()
    SetupWindow(root)
    root.mainloop()


if __name__ == "__main__":
    main()

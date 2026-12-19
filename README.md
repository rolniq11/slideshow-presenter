# Slideshow Presenter

A lightweight, standalone photo viewer and slideshow app (Ubuntu Linux and Windows). Pick one or
more folders (optionally including subfolders), order the pictures the
way you choose, and play a fullscreen slideshow. Launched on a picture, it
opens a windowed viewer where you can browse the folder and start the slideshow.

## Running it

1. Download `slideshow-presenter` (no Python install needed — everything is
   bundled inside).
2. Make it executable and run it:

   ```bash
   chmod +x slideshow-presenter
   ./slideshow-presenter
   ```

   Built and tested on Ubuntu 24.04 (glibc 2.39). It should run on that
   version or newer without any extra setup.

## Using it

The app has a dark, photo-first look: your folders show up as cover tiles,
and the controls float over the picture and fade out when you're not using
them.

- **Folders window**: click the *Add folder* tile to add as many folders as
  you like. Each tile shows a cover picture and how many photos it holds;
  hover a tile and click the × to remove it. Underneath you set the order,
  *Include subfolders*, *Captions* and the slideshow interval. **Play**
  (or `Enter`) starts the fullscreen slideshow; **Browse** opens all the
  folders in the viewer, and clicking a single tile opens just that folder.
  Your settings are remembered for next time
  (`~/.config/slideshow-presenter/config.json`).
- **Include subfolders**: when switched on, every subfolder of the
  chosen folders is scanned too; switch it off to use only the pictures sitting
  directly in those folders.
- **Order**: choose how images are sequenced —
  - *Shuffle (random)* — reshuffled each time the slideshow loops.
  - *Name (A→Z / Z→A)* — natural sort, so `img2` comes before `img10`.
  - *Date modified* (newest / oldest first).
  - *Date added* (newest / oldest first) — when the file was created or
    copied into the folder.
  - *Date taken* (newest / oldest first) — from the photo's EXIF data,
    falling back to the modified date for files without it.
  - *File size* (largest / smallest first).
  - *Folder, then name* — grouped by folder.
- **Viewer** (opens when you launch the app on a picture, or via Browse /
  a folder tile):
  - Shows the picture in a normal, resizable window with a floating bar:
    previous / counter / next, **Play**, and a `⋯` menu with the order,
    *Include subfolders*, slideshow interval, captions and filmstrip options.
  - A **filmstrip** of thumbnails along the bottom — click one to jump to
    it. Press `F` to hide or show it.
  - `←` / `→`, `Page Up` / `Page Down` or the mouse wheel move between the
    pictures; `Home` / `End` jump to the first / last one.
  - **Play** (or `F5`, `Enter`, `Space`, or double-click the picture) starts
    the fullscreen slideshow from the current picture. Exiting the
    slideshow brings you back to the viewer on the picture you stopped at.
  - The bar and file name fade out after a moment; move the mouse to bring
    them back. `Esc` closes the viewer.
- **During the slideshow**:
  - Move the mouse to reveal the floating control bar; it and the mouse
    pointer hide again after ~2.5s.
  - `Space` — play/pause · `←` / `→` — previous/next image · `Esc` — exit.
  - The bar has previous / play-pause / next, `−` / `+` to change the
    interval on the fly, a counter, and a close button.
  - Corrupt/unreadable image files are skipped automatically.

Supported formats: JPG, PNG, GIF, BMP, TIFF, WEBP.

## Opening it as a shortcut / "Open With" on images

The app accepts file and folder paths as command-line arguments, which opens
the windowed viewer on them instead of the setup screen:

```bash
./slideshow-presenter /path/to/photo.jpg        # whole folder, starting on this photo
./slideshow-presenter photo1.jpg photo2.jpg ...  # exactly this set of photos
./slideshow-presenter /path/to/folder            # everything in that folder
```

- **One image** → shows every image in that image's folder, starting on the
  one you picked.
- **Several images** (e.g. multi-selected in a file manager) → shows
  exactly that set, in your chosen order.
- A **folder** → shows the pictures in that folder.

Whether subfolders are included is remembered separately for this mode
(off by default, so clicking a picture shows just its own folder). Closing
the viewer quits the app.

### Add it to your app menu / "Open With" list

```bash
mkdir -p ~/.local/bin ~/.local/share/applications
cp slideshow-presenter ~/.local/bin/
chmod +x ~/.local/bin/slideshow-presenter

cat > ~/.local/share/applications/slideshow-presenter.desktop <<EOF
[Desktop Entry]
Type=Application
Name=Slideshow Presenter
Comment=View photos and play them as a fullscreen slideshow
Exec=$HOME/.local/bin/slideshow-presenter %F
Icon=image-x-generic
Terminal=false
Categories=Graphics;Photography;
MimeType=image/jpeg;image/png;image/gif;image/bmp;image/tiff;image/webp;
EOF

update-desktop-database ~/.local/share/applications
```

After that, right-click any image in your file manager → "Open With" →
"Slideshow Presenter" will appear in the list. You can also set it as the
*default* app for a given image type with:

```bash
xdg-mime default slideshow-presenter.desktop image/jpeg
```

(repeat for other mime types, e.g. `image/png`, as you like).

### Desktop icon (optional)

To also put a launchable icon on your Desktop:

```bash
cp ~/.local/share/applications/slideshow-presenter.desktop ~/Desktop/
chmod +x ~/Desktop/slideshow-presenter.desktop
gio set ~/Desktop/slideshow-presenter.desktop "metadata::trusted" true
```

(The `gio set ... trusted true` step is what GNOME Files needs to let you
double-click it instead of just showing it as untrusted text.)

### Windows

Build the `.exe` (see below), then right-click any picture → *Open with* →
*Choose another app* → *Choose an app on your PC* and pick
`dist\slideshow-presenter.exe`. Tick *Always use this app* to make
double-clicking a picture open it in the viewer.

## Source

`main.py` is plain Python (stdlib `tkinter` + `Pillow`), included alongside
the binary if you ever want to tweak behavior and rebuild:

```bash
pip3 install pillow pyinstaller          # needs python3-tk: sudo apt install python3-tk
pyinstaller --onefile --windowed --hidden-import=PIL._tkinter_finder main.py
```

(The `--hidden-import=PIL._tkinter_finder` flag matters — without it the
packaged binary fails to draw images at all.)

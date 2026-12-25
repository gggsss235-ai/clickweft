# ClickWeft — guide for AI assistants and new maintainers

This file is written for an AI coding assistant (or a human) who has just been handed this
repository and must understand it well enough to change it safely. Read it top to bottom once,
then use the section titles as a reference. Everything here describes the code as of
**version 1.7.0**. If code and this file disagree, the code wins — then fix this file.

---

## 1. What the project is

ClickWeft is a Windows 10/11 desktop utility. While it records, **every mouse click and every
keyboard shortcut takes a screenshot**. When recording stops, an editor opens where the user
reorders and captions the steps, draws on the screenshots, and exports the journey as a
flowchart (PNG, draw.io) or a step-by-step guide (Markdown, PDF, Word, interactive HTML).

Facts that must stay true:

| Rule | Why it matters |
|---|---|
| **100 % local and offline.** No network calls, no telemetry, no cloud OCR/AI, no update checks. | Core promise to users; the HTML export must also load nothing from the web. |
| **MIT licence**, original name and code. | Safe to publish. `pynput` is LGPL-3.0 (a dependency, not copied code). |
| **Python 3.10+**, Windows 10/11 target. The code imports and mostly runs on Linux/macOS for development and tests. | Don't use syntax newer than 3.10 (no `except*`, no `type X = …`). |
| **The UI never freezes.** Hooks and file writing happen off the UI thread. | See section 4. |
| **Old `.clickweft` files must keep opening.** | See section 5.3. |
| **Typed text is never recorded.** Only shortcuts. | See section 7. |

Stack: CustomTkinter 6 (window shell), Tkinter canvases (all custom drawing), Pillow (every
image, including the glass look), `mss` (screen capture), `pynput` (global mouse/keyboard
hooks and hotkeys), `ctypes` (Windows APIs), optional `winrt-*` packages (offline OCR).
Nothing else. Word, PDF, HTML and draw.io files are written by hand without libraries.

---

## 2. Run, test, build

```powershell
python install/install_requirement.py --venv   # installs requirements.txt into .venv (plain Python, no .ps1 needed)
.venv\Scripts\python.exe main.py                # add --always-hide to force the "hide the bar while capturing" mode
python -m unittest discover -s tests -v      # headless unit tests, about 2 seconds
python ocr.py some_screenshot.png out.png    # self-test of offline OCR (Windows only)
.venv\Scripts\python.exe install/install_exe.py   # builds dist\ClickWeft.exe (--console for a debug build)
.\build.ps1                    # same build from PowerShell, if scripts are allowed
```

On Linux, `pynput` needs an X display even to be imported, so run the tests with
`xvfb-run -a python -m unittest discover -s tests`. Tests that need a display skip themselves
with a clear message if there is none.

---

## 3. Repository map

```
main.py        FloatingBar: the glass pill (CTk window). Record/pause/stop, mode toggles, project open.
recorder.py    Recorder: hooks, capture, writer thread. Step dataclass. Windows window/DPI helpers.
keys.py        Pure logic that turns key events into labels such as "Ctrl+S" (no pynput import).
uia.py         Windows UI Automation through raw ctypes COM: names the control that was clicked.
editor.py      EditorWindow: flow canvas, inspector, export/copy menus, project save.
annotate.py    AnnotateWindow: the image editor (crop, pen, shapes, text, blur, Smart blur, Magnifier, Pin).
exporter.py    All exporters + the rendering helpers they share (thumbnails, markers, keycaps).
project.py     .clickweft save/load (a ZIP with PNGs and journey.json).
clipboard.py   Copy an image to the Windows clipboard (CF_DIB + "PNG").
ocr.py         Offline OCR via Windows.Media.Ocr (winrt), on a single worker thread; pure text rules for Auto-redact.
glass.py       Pillow-drawn frosted-glass surfaces: aurora background, sheets, panes, frost.
controls.py    GlassButton and GlassMenu: translucent controls drawn on a Tk canvas.
prefs.py       Local settings.json (preview width). Failures are ignored; defaults apply.
assets/        logo.svg, app_icon.png/.ico, make_icon.py (draws the icons with Pillow; it does not read the SVG).
install/       install_requirement.py (pip install, optional .venv) and install_exe.py (PyInstaller build + SHA-256).
tests/         unittest suite (keys, recorder logic, exporters, project files, editor layout maths, prefs, OCR text rules, build helpers).
build.ps1      PyInstaller one-file build.
README.md      User-facing documentation.   readme_for_ai.md   This file.
```

Sizes are modest (about 5,000 lines in total), so reading a whole module is normal.
Every module starts with a docstring that explains its role and constraints — read it first.

---

## 4. Runtime architecture and threads

Three kinds of thread cooperate. **Only the UI thread may touch Tk widgets.**

```
 pynput mouse hook thread ─┐   capture pixels NOW (mss), put raw job on a queue
 pynput keyboard hook thread ┘   (must return fast: Windows holds the click/key until we return)
              │ jobs: queue.Queue  (raw BGRA bytes + metadata)
              ▼
 writer thread (Recorder._write_loop)   encode PNG, Smart crop, caption, build Step objects
              │ events: queue.Queue  (StepAdded, HideOverlay, ShowOverlay, Finished, Failed, Hotkey)
              ▼
 UI thread (FloatingBar._poll every 10 ms via after())   reacts to events; opens the editor
```

Other threads and their rules:

* `uia.Probe` — one daemon thread asking UI Automation what is under the cursor. It is **started
  at the beginning of the click hook** so it runs in parallel with the screenshot; the writer
  collects the answer with a timeout (`uia.WAIT = 0.8 s`, then `SLOW_LOOKUP = 0.05 s` once it
  proved slow). The hook never waits for it.
* `keyboard.GlobalHotKeys` — the app's own shortcuts `Ctrl+Shift+F9` (record/pause/resume) and
  `Ctrl+Shift+F10` (stop). They only post a `Hotkey` event.
* Export, copy and OCR work run on worker threads started by the editor / annotate windows and
  report through a `queue.Queue` that the window polls with `after(100, …)`.
  Exports receive a **snapshot** (`dataclasses.replace` of each step) so the user can keep editing.
* `ocr.py` runs all WinRT calls on **one** `ThreadPoolExecutor(max_workers=1)` thread.

Rules that keep it responsive (do not break them):

1. A hook callback does only: filter → submit UIA lookup → (maybe hide the bar) → one `mss` grab →
   `jobs.put`. No PNG encoding, no disk, no Tk calls, no waiting on the UI beyond
   `HIDE_TIMEOUT = 0.3 s` (Windows kills slow low-level hooks).
2. Anything slow (encoding, exporting, OCR, clipboard encoding) belongs on a worker thread, and the
   result returns through a queue polled by `after()`.
3. Wrap hook callbacks in `try/except` and report through `Failed`; an exception in a pynput
   callback would silently stop the listener.
4. Never call `Tk` methods from a non-UI thread, not even `after()`.

### 4.1 Hiding the bar so it never appears in screenshots

`main.py` first tries `SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)` (Windows 10 2004+).
If that works the bar is invisible to capture and `Recorder.hide_overlay` is `False`.
Otherwise (or with `--always-hide`) the hook posts `HideOverlay(done_event)`, the UI thread hides the
bar and sets the event after `DwmFlush()`, the hook waits at most `HIDE_TIMEOUT`, grabs, then posts
`ShowOverlay`. Clicks inside the bar's rectangle (`Recorder.exclude_rect`, published by the UI) and
clicks on any window of this process are ignored.

---

## 5. Data model

### 5.1 `recorder.Step`

| Field | Meaning |
|---|---|
| `image_path` | PNG of the (possibly cropped or edited) screenshot, in a temp folder |
| `x`, `y` | click position **inside `image_path`** (changes when the image is cropped) |
| `screen_x`, `screen_y` | position on the virtual desktop (never changes) |
| `width`, `height` | size of `image_path` |
| `button` | `"left"`, `"right"`, `"middle"`, `"double"` or `"key"` |
| `caption` | text under the step; auto-filled, editable |
| `window_title`, `taken_at` | shown in details lines |
| `uid` | stable id (used by the editor's drag/undo logic) |
| `marker` | draw the red click circle (always `False` for keyboard steps) |
| `original_path`, `original_x`, `original_y` | the untouched full capture and the click position in it; set when Smart crop or an edit changed the image. "Restore original" uses them |
| `keys` | the shortcut of a keyboard step, e.g. `"Ctrl+S"`; empty for clicks |

Keyboard steps: `button == "key"`, `keys != ""`, `marker == False`, caption `Press Ctrl+S`.
`x`, `y` hold the mouse pointer position and may lie outside a window-mode image, so **never**
draw a click marker from them when `step.keys` is set — use `exporter.shows_click(step)`.

### 5.2 Coordinates

* A step's click lives in image pixels (`x`, `y`) and in desktop pixels (`screen_x`, `screen_y`).
* Annotation operations (`annotate.Op`) are stored in **original (uncropped) image coordinates** and
  replayed on the original, so editing is non-destructive until the user presses Apply; a crop shifts
  `x`, `y` by the crop origin and hides the marker if the click falls outside the crop.
* Everything is DPI-aware: `set_dpi_awareness()` runs before the first window. UI code uses
  *logical units* multiplied by `scaling` (see 8.2); image code uses real pixels.

### 5.3 The `.clickweft` file (project.py)

A ZIP (stored, not deflated) containing:

```
journey.json                 {"format": 1, "title": "...", "columns": 3, "steps": [ {...}, ... ]}
images/step-0001.png         the current image of each step
images/original-0001.png     optional: the untouched capture, when one exists
```

Each step record is `dataclasses.asdict(step)` minus `image_path`/`original_path`, plus
`"image_path"` and optionally `"original"` entries. **Compatibility rule: only add optional
fields and read them with `record.get(name, default)`.** 1.3 added `original*`, 1.4 added `keys`;
files written by older versions still load (there is a test for it). `FORMAT` is bumped only for a
breaking change, and `load` rejects other values. `load` writes files with **names it chooses**, never
names from the archive, so a crafted archive cannot escape the target folder. Saving writes to
`*.tmp` then renames, so a failed save never leaves a half file.

---

## 6. Recording pipeline in detail (recorder.py)

### 6.1 A click

`_on_click` (pynput thread) → `_handle_press(x, y, button)`:

1. Ignore buttons other than left/right/middle, clicks inside `exclude_rect`, clicks on our own windows
   (`window_under` returns `own_window=True`).
2. Double-click detection: same button, near the same place within the Windows double-click time
   (`_double_click_seconds`). A second click posts the job `"double"` instead of taking another
   screenshot; the writer relabels the previous step as `double`.
3. `lookup = self._probe.submit(x, y)` — starts the UI Automation query.
4. `_capture(...)`: optionally hide the bar, `mss` grab of the region from `_capture_region`, queue a job:
   `(size, bgra_bytes, x_in_image, y_in_image, screen_x, screen_y, button, title, lookup, smart, shortcut)`.

`_capture_region(monitors, x, y, mode, window_rect, pointer_inside=True)`: in `CaptureMode.SCREEN` it
returns the monitor under the point; in `WINDOW` mode the window rectangle clipped to the desktop
(falls back to the monitor for the desktop/taskbar, tiny windows, or a click outside the window).
`pointer_inside=False` is used by keyboard steps (capture the focused window wherever the pointer is).

### 6.2 The writer thread

`_write_loop(jobs, folder)` runs until it receives `None`. For each job it builds a Pillow image from the
BGRA bytes, applies Smart crop when requested, writes `step-NNNN.png` (and `original-NNNN.png`), picks the
caption, appends a `Step`, and posts `StepAdded(count)`. At the end it posts `Finished(steps)`.
Caption priority: keyboard → `Press <keys>`; else UI Automation (`uia.caption`); else
`default_caption` (`Left click in “Window title”` / `... at (x, y)`).

### 6.3 Smart crop (`smart_crop_box`)

Keeps `CROP_FRACTION = 0.5` of width and height (never below `CROP_MIN = 640×400`), centred on the click and
**shifted, not shrunk**, at screen edges. Returns `None` (leave the frame alone) when the crop would keep at
least `CROP_SKIP = 80 %` of the area or the image is already small. The marker position is converted into the
crop; the original frame is kept for "Restore original". Keyboard steps are never smart-cropped.

### 6.4 Automatic captions (uia.py)

Raw COM through `ctypes` (no `comtypes`, no generated code — generated modules are fragile under
PyInstaller). `_Session` calls `IUIAutomation` methods by vtable slot (`ElementFromPoint`, control view
walker, `get_CurrentControlType`, `get_CurrentName`, `Release`). `resolve` climbs at most `MAX_CLIMB = 3`
parents when the hit element is a label/icon/pane, `caption(button, type_id, name)` maps control types to verbs
(`Click 'Save'`, `Select 'File'`, `Select the 'View' tab`, `Click the 'Search' field`, `Toggle '…'`, and
right/double/middle variants). The whole module degrades to "no caption" on non-Windows systems, when COM
fails, or when the app is slow to answer. Every COM object must be released (tests check this with a fake).

### 6.5 Stopping

`Recorder.stop()` stops both listeners (one shared 2-second join budget so an in-flight capture can finish),
then queues `None` for the writer, which finishes and posts `Finished`. Temp folders are tracked in
`_folders` and removed by `cleanup()` after the editor closes.

---

## 7. Keyboard shortcut capture (keys.py + recorder.py)

`keys.Tracker` follows modifier keys and returns a label for each key press that forms a **shortcut**:

* a non-modifier key while **Ctrl, Alt or Win** is held, or a **function key F1–F24** (with or without Shift);
* never plain typing, Shift-only combos, Enter/Esc/Tab/arrows on their own, or media keys;
* labels list modifiers in the order Ctrl, Alt, Shift, Win: `Ctrl+Alt+Shift+Win+Key`;
* never the app's own `Ctrl+Shift+F9/F10` (`keys.RESERVED`).

Safety details (each is covered by a test, keep them):

* **AltGr**: Windows reports AltGr as Ctrl+Alt. If Ctrl and Alt are both held and the key produced a printable
  character (`@`, `€` …) the user is typing, so nothing is recorded.
* **Auto-repeat**: a key already down is ignored until released.
* **Lost key-up events** (for example Win+L): `Tracker(physical=...)` receives
  `recorder.modifier_is_down`, which asks `GetAsyncKeyState`. A modifier the system says is up is dropped, so
  a lost release can never turn ordinary typing into "shortcuts".
* `keys.py` reads `key.name` / `key.char` / `key.vk` with `getattr`, so it works with pynput objects and with
  simple fakes (that is how the tests drive it) and does **not import pynput**.

`Recorder._on_key_press` always updates the tracker, but records only while recording, not paused, and
`Recorder.record_keys` is true (the bar's "Shortcuts" toggle, default on). `_handle_shortcut` ignores the event
when `foreground_window()` belongs to this app (a shortcut pressed while a ClickWeft window has focus is for
ClickWeft itself), resets double-click tracking, and captures at the current pointer position with
`button="key"`. The frame is grabbed in the key-down hook, so it shows the screen **before** the shortcut acts.

Privacy: the tracker keeps only the set of keys currently held — no history, no text. Do not add logging of
raw key events, and do not extend recording to "all keys" without an explicit product decision.

---

## 8. User interface

### 8.1 Glass look (glass.py, controls.py)

Tk cannot do translucent widgets, so the look is **painted with Pillow** and shown on canvases:

* `glass.aurora(w, h)` — dark gradient with soft colour blobs (the "wall" behind panes).
* `glass.sheet(...)` / `glass.pane(base, box, radius, ...)` — frosted rounded surfaces with a light border
  and highlight, composited over the wall; `glass.frost` blurs what is behind; `still_frost` is the fallback
  used when live screen blur is unavailable.
* `main.FloatingBar` samples the pixels behind itself every `BACKDROP_MS = 200` ms (`_tick_backdrop`) so the
  bar is a live frosted-glass pill. The pill shape is `SetWindowRgn`.
* Colours are constants in `glass.py` (`BASE`, `TEXT`, `MUTED`, `ACCENT`, `CLICK`, `THREAD`). Use them; do not
  invent one-off hex codes.
* `controls.GlassButton(canvas, text, command, style)` — styles in `controls.STYLES`: `glass`, `ghost`,
  `accent`, `record`, `danger`. API: `place(x, y, w, h, scale, radius=None)`, `configure(text=, style=,
  enabled=)`, `contains(x, y)`, `invoke()`, `.box`. It is **not** a Tk widget: it draws two canvas items.
* `controls.GlassMenu(parent_canvas, owner_button, [(label, callback), ...])` — a popup list. It auto-sizes to
  the number of entries, closes on click-away, and a click on the owner button is left to the button. Create menus
  **last** in `_build` so they float above everything.

### 8.2 Layout units and scaling

Windows lay out in **logical units** (a number at 100 % scale) and multiply by `self.scaling` (read from the
current monitor DPI). `FloatingBar._layout` positions each button with `place(x, y, w, h, s)`; `BAR_W` and the
x offsets there are logical. If you add a button to the bar, shift the others and increase `BAR_W`.
`editor.EditorWindow.unit` plays the same role for the editor.

Gotchas:

* `Canvas.lift()` / `tkraise()` raise *canvas items*, not the widget. To raise a canvas widget above its siblings use
  `canvas.tk.call("raise", str(canvas))`.
* Anything drawn on a PhotoImage must keep a reference (the code stores them in dicts/attributes).
* Dialogs opened from a window with `-topmost` need `parent=` set, otherwise they hide behind it.
* Window-style tweaks (`SetWindowRgn`, display affinity) are re-applied after the window moves to another
  monitor scale (`_apply_window_style`).

### 8.3 Editor (editor.py)

`EditorWindow` shows the journey as a flow canvas (cards, arrows, click circles or keycaps), an inspector
(caption entry, details, buttons), a title field, a columns `−`/`+` stepper, zoom/fit/pan, drag-to-reorder,
delete with **Undo delete**, and the toolbar: **New**, **Save project**, **Copy ▾**, **Export ▾**.
Selection is `self.selected`; the list is `self.steps`. After any change call `refresh()`; mark `self.dirty`.
Closing asks to discard unsaved changes, and is blocked while an export or copy runs (`_exporting`, `_copying`).

`_write(function, extension, kind)` is the shared export routine: file dialog → snapshot of the steps → worker
thread calling `function(steps, path, columns=, title=)` → result through `self._results`, polled by
`_check_write`. Every exporter must therefore keep exactly that signature.

**Layout (v1.5).** The window is one canvas (`self.stage`) with two panes: the flowchart on the left and the
inspector on the right. The inspector's width is `side_fraction` of the window, clamped by `side_units`
(`SIDE_MIN`, `FLOW_MIN`). Presets are `PRESETS` (Small/Medium/Large); **Focus** (`focus_mode`) hides the flowchart and
makes the inspector span the window. `_layout()` positions everything and is cached on
`(width, height, scale, side_w, focus)`; call `_resize_side(fraction)` or `set_preview_size(name)` rather than
setting `side_fraction` yourself, because they also persist it (`prefs.update`) and schedule a refit.

**Preview.** `_render_preview()` draws the selected step at its current zoom into `_pv_box`. State: `_pv_zoom`
(`None` = fit), `_pv_origin` (top-left of the visible rectangle in picture pixels), `_pv_token` (changes with
the step, so the view recentres on the click). The maths is in four pure, tested module functions: `side_units`,
`fit_scale`, `clamp_origin`, `zoom_about` (keeps the point under the cursor fixed). Mouse handling is in
`_stage_*`: divider drag (dashed ghost line, applied on release), wheel zoom, drag pan, double-click.
`_caption_step` implements Enter/Shift+Enter in the caption box, and `_reveal(index)` scrolls the flowchart to a card.

**Keyboard focus rule.** Shortcuts are bound on both the flow canvas and the stage. Always give focus back with
`self._keys_focus()` (flow normally, stage in Focus mode, because the flow is hidden there); never call
`self.flow.focus_set()` directly or the arrow keys stop working in Focus mode.

The inspector's **Smart crop** button (`smart_crop`) applies the crop to an existing click step; it is disabled
for keyboard steps. **Edit image** (or double-click a card) opens the annotate window.

### 8.4 Image editor (annotate.py)

Tools: Crop, Pen, Highlight, Line, Arrow, Box, Text, Blur, **Smart blur**, **Magnifier**, **Pin** (`TOOLS`). `Op(kind, points, color,
width, text, size, alpha)` is one drawing operation; `paint(img, op)` renders it (supersampled, so edges are
smooth). The window keeps an op list with undo/redo, renders a preview from the original plus ops, and on
**Apply** writes `edit-<hex>.png`, moves the click position through the crop, and stores `original_*` once.
**Restore original** puts the untouched capture back (works after reopening a project because originals are saved).
The "Click circle" toggle sets `step.marker`; for keyboard steps it is disabled ("Keyboard step").
Smart blur (section 9) turns a hovered word's box into a mosaic `Op("hide", ...)`.

**Magnifier (`loupe`) and Pin (`pin`)** are *overlay* tools. Facts to keep when changing them:

* **Op format.** `Op("loupe", [centre, rim_point], color, width=border)`: the radius is the distance between the two
  points; the zoom is the module constant `LOUPE_ZOOM` (2.0), deliberately not stored in the op because `scaled()`
  multiplies numbers. `Op("pin", [centre], color, width=radius, text="3")`: the number is fixed when the pin is placed.
  All coordinates are in the pixels of `self.base`, like every other op, so crop, undo/redo and "Restore original"
  need no special handling. A plain click makes a lens of `LOUPE_RADIUS[level]`; a drag sets the radius
  (`LOUPE_MIN` is the floor). A pin follows the pointer until the button is released; its radius is
  `PIN_RADIUS[0] + PIN_RADIUS[1] * LEVELS[level]`, all per 1100 px of image (times `self.unit`).
* **Overlay order.** `render(base, ops)` paints every plain op in list order, then all loupes, then all pins
  (`OVERLAYS`). A lens copies pixels, so it has to run after every blur: a blur drawn after a magnifier still hides
  what the lens shows (a privacy rule, covered by a test). `_commit_many` and `_rebuild` therefore rebuild from
  `render()` whenever the list holds an overlay; without overlays the cheap incremental painting is unchanged. The
  edit list itself is never reordered, so undo and redo still go from the newest edit backwards.
* **Numbering.** `_next_pin()` is `1 + the pin ops in self.ops`; undo and redo keep the numbers consecutive. Pins already
  applied are baked into the saved picture, so numbering restarts at 1 when the editor is opened again for that step.
* **Colours.** The border and the pin's fill use the selected swatch (like every tool). The shadow uses `glass.BASE`, the
  pin's ring and digit use `glass.TEXT`/`glass.BASE`, whichever contrasts with the fill. No new hex codes.
* **Rendering.** Circles are drawn as supersampled coverage masks averaged down (`_coverage`), on 1x layers, so there
  is no halo; the shadow is a 1x blur. The lens source comes from the picture as it is when painted (`_crop_clamped`
  repeats edge pixels near the border instead of black). The live loupe preview paints on a full-resolution patch of
  `self.composite` (`_preview_loupe`), then scales it down, so it is as sharp as the result.
* **Toolbar.** With 11 tools the first row uses `TOOL_W`/`TOOL_STEP` (82/86 units); the hint gets about 235 units at
  the minimum width. Labels must stay short enough for 82 units.

**Auto-redact** (button `redact_button`, second toolbar row) blurs private data in one click:
`auto_redact()` → `_start_ocr()` (or the cached words, see below) → `_poll_ocr()` → `_finish_redact()`, which calls
`ocr.find_sensitive_boxes(words, size=base.size)`, builds one `_blur_op(box)` per box (the exact format Smart blur
uses) and adds them with `_commit_many()` (one undo step per box, a single redraw). Facts to keep when changing it:

* **Coordinates.** Every `Op` is in the pixels of `self.base`, the picture this window edits (it can already be a
  Smart-cropped or earlier edited image, never the project's `original_path` unless "Restore original" was used, which
  swaps `self.base`). OCR therefore always runs on `self.base`, and the boxes need no conversion.
* **Shared OCR cache.** `_words`, `_ocr_base` and `_ocr_error` belong to Smart blur and Auto-redact alike; a picture is
  read once. `_ocr_error` holds the raw reason a read failed and makes the next click retry. `_redact_pending` marks a
  click that is waiting for the read; `_poll_ocr` finishes it, or cancels it with a message if the picture was swapped.
* **No duplicates.** A repeated click skips boxes that are already `hide` ops ("Everything found is already blurred").
* **Feedback.** `_notify(text)` shows a message in the hint area for a few seconds, whatever the tool; the button shows
  "Scanning…" and is disabled while waiting. Nothing blocks the UI thread (polling with `after`).
* **Toolbar.** Row two is laid out from running x positions (`SWATCH_STEP`, button widths in `_layout`); the window's
  `minsize` of 1220 leaves about 20 units spare. Check for overlaps after adding a button.

### 8.5 Bar (main.py)

`FloatingBar(ctk.CTk)`: mode toggle (Screen/Window), **Smart crop**, **Shortcuts**, Record/Pause/Resume, Stop,
Open, close. `Recorder` events arrive in `_poll` → `_handle`. States are `idle`, `recording`, `paused`
(`_set_state`). Failures during recording pause it first, so clicks on the error dialog are not recorded, and
only one error dialog can be open at a time (`_dialog()` context manager). While the editor is open the bar is
withdrawn and returns (topmost, without stealing focus) when the editor closes.

---

## 9. Offline OCR for Smart blur (ocr.py)

`Windows.Media.Ocr` through the small `winrt-*` packages; works with no internet, using the OCR languages that
Windows has installed (falls back to `en-US`). Public API: `available()`, `recognize(image) -> list[Word]`,
`recognize_async(image) -> Future`, pure helpers `word_at`, `line_box`, `padded`, exception `Unavailable`
with a user-friendly message (for example "no OCR component installed" for COM error `0x80040154`).
Details that took effort to find:

* The image is upscaled ×2 (`UPSCALE`, capped by `UPSCALE_MAX_PIXELS`) because small UI text is read far better.
* winrt **3.x** (Python 3.10) and **4.x** (3.11+) differ in how a `SoftwareBitmap` is created from a buffer;
  `_bitmap()` tries several `create_copy_from_buffer` overloads. Do not simplify it.
* All WinRT use is confined to one worker thread; the COM apartment is initialised there once.
* Packages are conditional in requirements (`sys_platform == "win32"`), so Linux development works without them.
* winrt ships its own PyInstaller hook; the build adds `--collect-submodules winrt`.

In `annotate.py`, hovering highlights the word under the pointer (`Shift` = the whole line), a click blurs it, and
a drag blurs a free area. If OCR is unavailable the tool says why and the drag blur still works.

### 9.1 Auto-redact rules (`ocr.find_sensitive_boxes`)

`find_sensitive_boxes(words, pad=4, size=None) -> list[(left, top, right, bottom)]` is **pure** (no WinRT, no Tk) and is
what `tests/test_ocr.py` covers. Words are grouped by `Word.line`, sorted left to right and joined into one string
per line, so a phone number or card number that the recogniser split into several words still matches as one
item. A gap wider than `GAP_BREAK` text heights (a separate column) becomes a line break that no pattern crosses.
`_glued()` re-joins emails split around `@` or before `.com`. Rules, each a compiled `re` pattern:

| Kind | Rule |
|---|---|
| Email | `local@domain.tld`, TLD of two letters or more (`user@localhost` is ignored) |
| IPv4 | four octets 0-255, optional `:port` (`256.1.1.1`, `10.0.19045.3693` and 5-part versions are ignored) |
| Long number | 12 to 32 digits, optionally grouped by single spaces or dashes (cards, national ids, account numbers) |
| Phone | 8 to 15 digits, accepted by `_plausible_phone`: a leading `+`, parentheses, dashes in 3+ groups or after a leading 0, a leading 0 with spaces or no separator, `3-3-4` groups, or `06.12.34.56.78` |

`_plausible_phone` rejects dates (`2026-12-24`, `24.12.2026`), year ranges (`2019-2024`), thousands groups
(`12 345 678`), dotted versions and plain 8 to 11 digit runs without a leading 0. Matches from all rules on a line are
merged first, so two rules hitting the same text give one box. A date written next to a phone number is skipped
(`_phone_spans`), but adjacent number groups that add up to 12 digits or more count as one long number, so such a
date can still be blurred with it; that errs on the side of hiding too much. Boxes are widened with
`padded(box, size, minimum=pad)`, returned as ints, and sorted top to bottom. `python ocr.py shot.png out.png` draws
what would be blurred in blue; use it on a real Windows PC to judge accuracy. To add a rule, add a pattern or a
check, then cover a positive and a negative case in `tests/test_ocr.py`.

---

## 10. Exporters (exporter.py)

All have the signature `export_x(steps, path, columns=3, title="User Journey")`, raise `ValueError` for an
empty list, and write atomically (temporary file then rename) where files are produced in one piece.

| Function | Output | Notes |
|---|---|---|
| `export_png` | one stitched flowchart PNG | `render_flowchart(steps, columns, scale, title, max_pixels)`; arrows between cards; click circles; keycaps for keyboard steps. Also used by "Copy full flowchart" |
| `export_drawio` | `.drawio` XML | one image cell per step with the image embedded as base64, a separate editable ellipse for the click marker, a rounded rectangle for keycaps, connector edges with `source`/`target` so arrows follow the cards |
| `export_markdown` | `.md` + `<name>_images/` | numbered steps, captions, URL-quoted relative image links, Markdown escaping (`_md`) |
| `export_pdf` | `.pdf` | hand-written writer `_PdfFile`; pages are drawn with Pillow at 200 DPI (A4) and embedded as JPEG; Unicode title as UTF-16BE |
| `export_docx` | `.docx` | hand-written Office Open XML (`[Content_Types].xml`, `document.xml`, `styles.xml`, footer, core properties, `media/step-N.png`). Real Word styles (Title, Subtitle, Heading 1 → navigation pane), picture alt text, page-number footer, **RTL paragraphs** (`<w:bidi/>`) when a caption starts with an Arabic/Hebrew letter |
| `export_html` | one `.html` | self-contained; step data as JSON in `<script type="application/json" id="data">` with `<` escaped as `\u003c`; WebP images (PNG fallback) as data URIs; vanilla JS, keyboard/touch navigation, `dir="auto"` captions; keycaps built with `textContent` (never `innerHTML`) |

Shared helpers: `render_step(step, marker=True, max_side=None)` returns the annotated image (click circle or
keycaps drawn), `thumbnail(...)` for cards, `draw_marker`, `draw_keys(image, label, height)`,
`shows_click(step)`, `step_details(step)`, `load_font`, `wrap_text`, `fit`.

### Adding a new export format

1. Write `export_<name>(steps, path, columns=3, title="User Journey")` in `exporter.py`; use `render_step` for images.
2. Add `def export_<name>(self): self._write(ex.export_<name>, ".ext", "Description")` to `EditorWindow`.
3. Add an entry to the `GlassMenu` list for `export_menu` in `EditorWindow._build`.
4. Add a test in `tests/test_exporters.py` (valid container, escapes markup, rejects an empty list), document it in `README.md`.

---

## 11. Windows-specific code and rules

* All Win32 calls use `ctypes`. **Do not set `argtypes`/`restype` on the shared `ctypes.windll.user32`** —
  other modules (and Tk itself) share it and signatures clash. Create a **private** handle
  (`ctypes.WinDLL("user32", use_last_error=True)`) per module, as `recorder.py`, `clipboard.py` and `main.py` do.
* Window helpers in `recorder.py`: `window_under(x, y)` and `foreground_window()` both return
  `(rect_or_None, title, belongs_to_this_app)` via `_describe_window(hwnd)` (root window, extended frame bounds,
  owner for pop-ups, shell windows `Progman/WorkerW/Shell_TrayWnd` give `None`). Off Windows they return
  `(None, "", False)`.
* `grab_region` is a cheap GDI `BitBlt` sampler (without `CAPTUREBLT`, which avoids cursor flicker) used only for the live
  glass backdrop in `main.py`; real screenshots always go through `mss`.
* `clipboard.py`: `prepare(image)` (any thread; builds `CF_DIB` and `PNG` bytes) and `put(formats, owner)` (UI thread
  only; `OpenClipboard(hwnd)`); `read_dib()` is a self-test helper.
* DPI: `SetProcessDpiAwareness(2)` (per-monitor) before any window exists.

---

## 12. Testing

`tests/` (stdlib `unittest`, headless, offline): key logic (`test_keys.py`), Auto-redact text rules (`test_ocr.py`), Magnifier and Pin painting and overlay order (`test_annotate_tools.py`), build helpers kept in step with `build.ps1` (`test_install.py`), crop box, captions, UIA resolution
with a fake COM session, the writer thread with synthetic jobs, window-region logic (`test_recorder.py`), all
exporters and project round trips including a file in the pre-1.4 layout (`test_exporters.py`), the editor's layout
maths (`test_layout.py`) and the settings file (`test_prefs.py`).
Add a test with every behaviour change; prefer pure functions that can be tested without a display.

Things that can only be checked on real Windows (the previous maintainers could not): the live glass blur and
"hidden from capture" behaviour, high-DPI and multi-monitor placement, real `Windows.Media.Ocr` accuracy, real UI
Automation names (browsers often return nothing), pasting the clipboard into Paint/Word/Chrome, AltGr behaviour of
a physical keyboard, Word's rendering of the `.docx`, SmartScreen/antivirus reactions to the unsigned `.exe`.

Techniques that worked during development (useful if you can't reach a Windows PC):

* **GUI tests with real input on Linux**: `xvfb-run -a -s "-screen 0 1600x900x24" python script.py`, driving the app
  with `pynput` mouse/keyboard `Controller`s against a tiny Tk "dummy" window. Read widget geometry from
  `winfo_rootx()` and `GlassButton.box`; keep prints unbuffered (`python -u`) because `os._exit` skips flushes.
* **Windows Python under Wine** (Wine 9, CPython for Windows): run the same scripts to exercise `ctypes`
  Win32 paths, `GetAsyncKeyState`, foreground-window logic and the PyInstaller build. Run via
  `wine64 explorer /desktop=name,1600x900 python.exe ...` and redirect stdout to a file. PyInstaller under Wine must be
  launched through `wine64 cmd /c build.bat` with output redirected, or it fails with "can't initialize sys standard
  streams". Wine has no OCR component and no UI Automation provider, so those paths report "unavailable".
* **HTML export**: open it in headless Chromium (Playwright) and assert marker/keycap positions, navigation keys,
  and zero network requests / console errors. Mobile width is 390 px.
* **PDF**: `qpdf --check`, `pdfinfo`, `pdftoppm`. **Word**: LibreOffice `soffice --headless --convert-to pdf` and
  `python-docx` as independent readers (test-time tools only, never runtime dependencies).

---

## 13. Invariants and traps (read before changing code)

1. **Hook latency.** Anything slow added to `_handle_press` / `_handle_shortcut` can make Windows drop the hook.
2. **Never block the UI thread** on a file dialog result, export, OCR or clipboard encoding.
3. **Export snapshots.** Exporters receive copies of the steps; never read live UI state in a worker.
4. **Optional fields only** in `.clickweft` (section 5.3). `FORMAT` stays `1`.
5. **Marker logic**: always go through `exporter.shows_click(step)`; it is false for keyboard steps and for clicks
   cropped out of the image.
6. **Coordinates after edits**: crop changes `x, y`; `original_x/original_y` stay relative to the original.
7. **Keycaps and click circles are drawn at render time** and are not baked into `edit-*.png` files, so toggling or
   restoring stays possible.
8. **HTML export**: build DOM with `textContent`, escape `<` in embedded JSON, no external URLs, no `container-type`
   on `.shot` (it collapsed the image width once — the keycap size is set from script instead).
9. **XML writers** (docx, draw.io) must strip characters XML cannot hold (`_xml`, `_xml_safe`) and escape attributes.
10. **Windows `ctypes`**: private `WinDLL` handles with explicit `argtypes`/`restype`; pass `POINT` structures by value
    where the API wants that (UI Automation `ElementFromPoint`).
11. **OCR/winrt** only on the OCR worker thread; keep the `_bitmap` overload fallbacks.
12. **Filenames delivered to users** use only letters, digits, spaces and `. _ -` (the desktop app rewrites other
    characters and breaks links). Exports write `user-journey.<ext>` by default.
13. **Version string** lives in `main.py` (`VERSION`) and in the README badges/notes; the AppUserModelID uses it.
14. Pillow `ImageDraw.rounded_rectangle` has no antialiasing — draw large and downscale (see `draw_keys`).
15. The temp folder of a session is removed by `Recorder.cleanup()`; do not store anything the user needs there.
16. **Editor geometry is in logical units**; multiply by `self.scaling` only when talking to Tk. Hit zones such as
    `_grip_zone` and `_pv_box` are stored in pixels. Check any layout change at 1100x680 (the minimum), 1366x768 and
    1920x1080, in split and Focus mode, and with an empty journey.
17. `prefs.py` may only store layout numbers. Do not put captions, paths or any journey content in it, and never
    let a settings error reach the user.
18. The PyInstaller command exists in three places that must stay identical: `build_command()` in `install/install_exe.py`,
    `build.ps1` and the README. Test a change of it with a real build (Wine is enough), not only with `--dry-run`.

---

## 14. Recipes

**Add a tool to the image editor.** Add `(id, label)` to `annotate.TOOLS` and a hint to `HINTS`; handle it in
`_press/_motion/_release`; add a branch in `paint()` that draws an `Op` of that kind (coordinates in original
pixels, widths scaled by `scaled`/`LEVELS`); the tool bar layout in `_layout` positions buttons in a row, so
adjust `TOOL_W`/`TOOL_STEP`. A tool that copies pixels or must stay on top belongs in `OVERLAYS` (see 8.4).

**Add a field to `Step`.** Add it **with a default** at the end of the dataclass; it is saved automatically by
`project.save` (`asdict`); read it back in `project.load` with `record.get(name, default)`; copy semantic: `replace(step)`
already copies it; add a round-trip test, including a file without the field.

**Add a button to the floating bar.** Create a `GlassButton` in `FloatingBar._build`, `place` it in `_layout`
(logical units), widen `BAR_W`, and keep the right-to-left reading order consistent; the window region (`SetWindowRgn`)
is recomputed from `BAR_W`.

**Change the global hotkeys.** Edit `recorder.HOTKEYS` (pynput syntax) **and** `keys.RESERVED` (so they are not
recorded as steps), plus the README table and the bar hint text.

**Add a capture rule for keyboard steps.** Edit `keys.Tracker.press` and add tests to `tests/test_keys.py`; keep the
"never record typed text" promise.

**Support a new language in captions.** Captions come from UI Automation names (already localised by Windows)
wrapped in English verbs from `uia.KINDS`; localise by replacing those verb strings.

---

## 15. Build and release

`install/install_exe.py` is the preferred way to build: plain Python (it works when Windows blocks `.ps1` scripts), run as
`python -m PyInstaller` (it works when `pyinstaller` is not in PATH), it checks that the requirements are installed,
creates the icons only if they are missing (`assets/make_icon.py` draws them with Pillow), adds `--collect-submodules winrt`
only when the OCR packages are installed, prints and saves the SHA-256, and has `--console` and `--dry-run`.
`install/install_requirement.py` runs `pip install -r requirements.txt` with the Python that runs it, or in `.venv` with
`--venv`; it switches to `.venv` by itself when the Python is "externally managed" (PEP 668) and reports whether the OCR
packages are present. `build.ps1` is the older PowerShell equivalent. Both run

```
pyinstaller --noconfirm --clean --onefile --windowed --name ClickWeft --icon assets/app_icon.ico \
  --add-data "assets:assets" --collect-all customtkinter --collect-submodules winrt \
  --hidden-import pynput.mouse._win32 --hidden-import pynput.keyboard._win32 main.py
```

(`install_exe.py` writes the `--add-data` separator with `os.pathsep`; PyInstaller 6 also accepts `:` on Windows.) `main.BASE_DIR` uses `sys._MEIPASS` when
frozen. A release is: bump `VERSION`, update README, run the tests, build, smoke-test the `.exe` (bar appears, record
two clicks and one shortcut, open the editor, export every format), attach `dist/ClickWeft.exe` to a GitHub Release.
The unsigned executable may trigger SmartScreen/antivirus warnings because it installs input hooks; say so in release
notes.

---

## 16. Known limitations and ideas

* Real Windows verification of the items listed in section 12 is still owed.
* UI Automation names are empty in some browsers/games/Java apps; the fallback caption is used.
* Keyboard steps use the pointer position for `x, y` but show no marker; a future version could show where the focus is.
* Recording is limited by memory for very long sessions (frames are queued as raw bytes before encoding).
* Ideas: video/GIF export, per-step annotations in HTML, redaction presets (emails, numbers) using the OCR words,
  an installer, code signing, localisation of the UI strings.

---

## 17. Version history

| Version | Highlights |
|---|---|
| 1.0 | Floating bar, click recorder (screen/window), flow editor, PNG and draw.io export, PyInstaller build |
| 1.1 | Frosted-glass UI, global hotkeys, `.clickweft` save/open |
| 1.2 | Image editor (`annotate.py`): crop, pen, highlight, shapes, text, blur, colours, undo/redo, restore original |
| 1.3 | Automatic captions (UI Automation), Smart crop, Markdown/PDF/HTML export, copy to clipboard, offline Smart blur (Windows OCR) |
| 1.4 | Word (.docx) export, keyboard-shortcut steps (`keys.py`, "Shortcuts" toggle, keycaps in every export), unittest suite, this guide |
| 1.5 | Resizable editor: draggable divider, S/M/L presets and Focus mode, preview zoom/pan, Enter-to-next-caption, flowchart auto-scroll, `prefs.py` (remembers the preview width) |
| 1.6 | Auto-redact in the image editor: one click blurs emails, phone numbers, IPv4 addresses and long numbers found by the offline OCR (`ocr.find_sensitive_boxes`, `annotate.auto_redact`) |
| 1.7 | Magnifier (2x round zoom callout) and numbered Pin tools in the image editor, drawn on top of every other edit (`annotate.render`, `OVERLAYS`) |

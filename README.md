<p align="center"><img src="assets/logo.svg" width="120" alt="ClickWeft logo"></p>
<h1 align="center">ClickWeft</h1>
<p align="center"><b>Every click, woven into a flow.</b></p>
<p align="center">
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/Windows-10%20%7C%2011-0078D6" alt="Windows 10 | 11">
  <img src="https://img.shields.io/badge/GUI-CustomTkinter-6C7BFF" alt="CustomTkinter">
  <img src="https://img.shields.io/badge/License-MIT-2FD9B9" alt="MIT License">
</p>

ClickWeft is a small Windows tool for mapping user journeys. Press **Record**, use any
application as usual, and each mouse click (and each keyboard shortcut such as `Ctrl+S`)
becomes a screenshot. When you stop, the screenshots are linked into a flowchart you can
edit and export.

## Features

- **Glass interface:** frosted translucent bar and editor over an aurora backdrop. The
  bar blurs whatever is behind it live on Windows 10 2004 and later
- **One capture per click**, grabbed on mouse-down, before the interface reacts
- **Keyboard shortcuts become steps:** pressing `Ctrl+S`, `Alt+Tab`, `F5` and the like
  captures the screen as normal, with the keys shown as keycaps on the picture. Typed text
  is never recorded
- **Floating pill bar** that stays on top and never appears in your screenshots
- **Global shortcuts:** `Ctrl+Shift+F9` record / pause / resume, `Ctrl+Shift+F10` stop
- **Two capture modes:** the whole monitor you clicked, or only the window you clicked
- **Flow editor:** thumbnails, click markers with X/Y coordinates, connecting arrows,
  editable captions, drag-to-reorder, delete and undo
- **Big preview you can resize:** drag the divider, pick **S / M / L**, or press `F` for
  **Focus**, which hides the flowchart so the selected step fills the window. Zoom with the
  wheel, pan by dragging, and check small text without opening the image editor. Your
  choice is remembered
- **Fast caption review:** `Enter` in the caption box jumps to the next step with its text
  selected, and the flowchart scrolls to follow you
- **Image tools:** crop, pen, highlighter, line, arrow, box, text and blur (to hide
  passwords or personal data), with a colour palette, three stroke sizes, undo / redo and
  "Restore original". Edits are drawn at full resolution
- **Double-click detection:** a double-click is one step, not two
- **Automatic captions:** each step is named after the control you clicked, for example
  `Click 'Save'` or `Select 'File'` (Windows UI Automation, read locally)
- **Smart crop:** optionally keep only the area around each click; the full capture is
  kept so **Restore original** brings it back
- **Auto-redact:** one click blurs email addresses, phone numbers, IPv4 addresses and long
  numbers (cards, ids) found by the same offline OCR. Each one is a separate edit you can undo
- **Magnifier and numbered pins:** call attention to small details with a round 2x zoom and
  numbered badges. Both are drawn on top, so a blur you add later still hides what the lens shows
- **Smart blur:** click a word to blur it, `Shift` + click for the whole line, using the
  OCR engine built into Windows (offline)
- **Save and reopen:** `.clickweft` project files keep every capture, caption and layout
- **Exports:** PNG flowchart, editable [draw.io](https://www.diagrams.net/) file,
  **Markdown**, a printable **PDF guide**, a **Word document** and a single-file
  **interactive HTML** guide
- **Copy to clipboard:** the selected step's image or the whole flowchart
- **Local only:** no network code, no account, no telemetry. Nothing leaves your computer

## Installation

Requires Windows 10 or 11 and Python 3.10 or newer.

```powershell
git clone https://github.com/<gggsss235-ai>/clickweft.git
cd clickweft
python install/install_requirement.py --venv
.venv\Scripts\python.exe main.py
```

`install/install_requirement.py` installs `requirements.txt` into a private `.venv` folder
(leave out `--venv` to use the Python you are running). It is a Python script, so it works
even when Windows blocks PowerShell scripts, and you never have to activate anything. The
usual manual way also works: `pip install -r requirements.txt`, then `python main.py`.

## Usage

1. Drag the bar wherever you like and choose **Screen** or **Window**.
2. Press **● Record**, then use your application. The bar shows the number of steps.
3. Use **Pause** around anything you do not want captured. The **Shortcuts** switch on the
   bar (on by default) decides whether keyboard shortcuts are recorded too. The shortcuts
   `Ctrl+Shift+F9` and `Ctrl+Shift+F10` work while another application has focus.
4. Press **■ Stop** to open the flow editor.
5. Edit captions, reorder or delete steps, set the title and the number of columns.
   Select a step and press **Edit image** (or double-click its card) to crop it or draw on it.
6. Use **Export ▾** for PNG, draw.io, Markdown, PDF, Word or HTML, **Copy ▾** to put an image on
   the clipboard, or **Save project** to keep working later. **Open** on the bar
   reopens a saved `.clickweft` project.

| Editor shortcut | Action |
| --- | --- |
| `←` / `→` | Select previous / next step |
| `Ctrl` + `←` / `→` | Move the selected step |
| `Delete` / `Ctrl+Z` | Delete step / undo delete |
| `Ctrl+S` | Save project |
| `Ctrl+C` | Copy the selected step's image to the clipboard |
| `Ctrl+1` … `Ctrl+3` | Preview size Small / Medium / Large |
| `F` or `Ctrl+4` | Toggle **Focus** (preview fills the window); `Esc` leaves it |
| `+` / `-` | Zoom the preview in / out |
| `0` / `1` | Fit the whole picture / show it at 100% |
| Mouse wheel over the preview | Zoom around the pointer |
| Drag the preview (when zoomed) | Pan |
| Double-click the preview | Toggle fit and zoom |
| Drag the divider (double-click to reset) | Resize the preview side |
| `Enter` / `Shift+Enter` in the caption box | Next / previous step, caption selected |
| Double-click a card | Edit its image |
| Drag on empty space | Pan the flow |
| `Ctrl` + mouse wheel | Zoom the flow |
| `Shift` + mouse wheel | Scroll sideways |

Shortcuts apply after clicking inside the flow area or the preview.

### Image editor

| Tool | What it does |
| --- | --- |
| Crop | Drag the area to keep; the click circle follows the crop |
| Pen / Highlight | Freehand drawing / translucent highlighter |
| Line / Arrow / Box | Drag to draw. Hold `Shift` for straight, 45° or square shapes |
| Text | Click, type, press `Enter` |
| Blur | Pixelates the area you drag over |
| Smart blur | Click a word to blur it, `Shift` + click for its whole line. Drag instead to blur an area |
| Magnifier | Click for a round 2x zoom callout over a small detail, or drag outward to choose its size |
| Pin | Click to place a numbered badge (1, 2, 3, ...). Drag before letting go to adjust. Size follows `S` / `M` / `L` |
| Auto-redact (button) | Blurs emails, phone numbers, IPv4 addresses and numbers of 12 or more digits in one click. `Undo` removes them one at a time |

`Ctrl+Z` / `Ctrl+Y` undo and redo, `Esc` cancels. **Click circle** switches the red
click marker on or off for that step. **Apply** keeps your edits; the untouched capture is
stored in the project, so **Restore original** still works after reopening it.

### Automatic captions

When you click, ClickWeft asks Windows UI Automation which control is under the pointer and
names the step after it. The lookup starts in parallel with the screen capture and never
delays the click. If Windows cannot tell (some games, drawn-from-scratch interfaces, and
browsers that have not switched on accessibility), the caption falls back to
`Left click in "Window title"`. You can always edit captions by hand.

### Keyboard shortcut steps

With **Shortcuts** on, a key combination that uses `Ctrl`, `Alt` or the Windows key, or a
function key (`F1` to `F24`), creates a step just like a click: the screen is captured the
moment you press the keys, before the program reacts, and the step is captioned
`Press Ctrl+S`. The keys appear as keycaps at the bottom of the screenshot in every export.
Mouse clicks keep working exactly as before.

- **Typed text is never recorded.** Letters, digits and `Shift` alone create nothing, so
  passwords and messages are not captured. ClickWeft only remembers which keys are held down
  right now, never what you typed.
- Characters typed with `AltGr` (such as `@` on some keyboards) are recognised as typing.
- ClickWeft's own shortcuts (`Ctrl+Shift+F9` and `Ctrl+Shift+F10`) are not recorded, and
  neither are shortcuts pressed while a ClickWeft window has the focus.
- In **Window** mode a shortcut captures the window that has the focus.
- Switch **Shortcuts** off on the bar to record clicks only.

### Smart crop

Switch **Smart crop** on in the bar before recording to keep about half the width and
height of the capture around each click (never less than 640 × 400 pixels). The click circle
moves with the crop and the crop is shifted, not shrunk, near screen edges. The full capture
is stored in the project, so **Restore original** in the image editor still gives it back.
In the editor, **Smart crop** applies the same crop to a step that is already recorded.

### Export formats

| Format | Result |
| --- | --- |
| PNG | One high-resolution glass-style flowchart |
| draw.io | Editable diagram with embedded screenshots and linked arrows |
| Markdown | `name.md` with numbered steps, plus `name_images/` next to it (relative links) |
| PDF | Printable A4 guide: title, step numbers, captions and annotated screenshots |
| Word | `.docx` guide with a title, a heading per step (so Word's navigation pane lists them), the window and time, and the screenshot. Right-to-left captions such as Arabic are laid out right to left. Needs no Word installation to create |
| HTML | One offline file with embedded images; step through with the buttons, arrow keys, or the step list |

Markdown and HTML show any caption text exactly as a browser would (including right-to-left
scripts). PNG and PDF are drawn with Pillow, so very complex scripts may not shape perfectly.

### Offline text recognition (Smart blur)

Smart blur uses `Windows.Media.Ocr`, the recognition engine that ships with Windows 10 and
11. It runs on your computer, with no internet connection, cloud service or extra program.
It needs the small `winrt-*` packages from `requirements.txt` and an OCR language installed in
Windows (Settings, Time & language, Language & region; most language packs include it).
Without them the tool says so and still works as a plain blur you drag. To test recognition
on a screenshot: `python ocr.py screenshot.png boxes.png`.

Auto-redact uses the same engine and only looks for four kinds of data (emails, phone
numbers, IPv4 addresses, long numbers). It does not recognise names, addresses or passwords.
To see what it would blur in a screenshot: `python ocr.py screenshot.png boxes.png` draws the
words in red and the items it would hide in blue.

Automatic recognition can miss text or misread digits, so check the result before sharing a
picture that hides something sensitive.

## Building the standalone .exe

```powershell
python install/install_exe.py
```

Run it with the Python that has the requirements installed (for a `.venv`, that is
`.venv\Scripts\python.exe install/install_exe.py`). The result is `dist\ClickWeft.exe`; its
SHA-256 is printed and saved next to it. Attach both to a GitHub Release.
Add `--console` for a debug build that keeps a console window so startup errors are visible,
or `--dry-run` to only print the PyInstaller command.

The script runs PyInstaller as `python -m PyInstaller`, so it works even when `pyinstaller`
is not in your PATH. The equivalent manual command is:

```powershell
python -m PyInstaller --noconfirm --clean --onefile --windowed --name ClickWeft --icon assets/app_icon.ico --add-data "assets;assets" --collect-all customtkinter --collect-submodules winrt --hidden-import pynput.mouse._win32 --hidden-import pynput.keyboard._win32 main.py
```

`build.ps1` does the same from PowerShell if your system allows running scripts.

## Project structure

```
clickweft/
├── main.py          # Entry point and floating glass control bar
├── recorder.py      # Global mouse and keyboard listeners and capture engine
├── keys.py          # Turns key presses into shortcut labels (never typed text)
├── editor.py        # Flow preview and step editor
├── exporter.py      # Layout; PNG, .drawio, Markdown, PDF, Word and HTML export
├── annotate.py      # Image editor: crop, draw, text, blur, Smart blur, Magnifier, Pin
├── uia.py           # Names the clicked control (Windows UI Automation, ctypes only)
├── ocr.py           # Offline text recognition (Windows.Media.Ocr) and Auto-redact's text rules
├── clipboard.py     # Copy images to the Windows clipboard
├── glass.py         # Frosted-glass rendering (Pillow)
├── prefs.py         # Tiny local settings file (preview width only)
├── controls.py      # Translucent buttons drawn on a canvas
├── project.py       # .clickweft save / open
├── assets/
│   ├── logo.svg
│   ├── make_icon.py # Regenerates app_icon.png and app_icon.ico
│   ├── app_icon.png
│   └── app_icon.ico
├── tests/           # Unit tests: python -m unittest discover -s tests
├── install/
│   ├── install_requirement.py  # Installs requirements.txt (optionally into .venv)
│   └── install_exe.py          # Builds dist\ClickWeft.exe with PyInstaller
├── build.ps1
├── requirements.txt
├── LICENSE
├── README.md
└── readme_for_ai.md # Architecture guide for AI assistants and new maintainers
```

## How it stays responsive

| Thread | Job |
| --- | --- |
| Mouse and keyboard hooks (pynput) | Grab raw pixels while Windows holds back the click or key |
| UI Automation | Looks up the clicked control's name, in parallel with the capture |
| Writer | Encodes PNG files, applies Smart crop, collects the control names |
| UI (Tk) | Polls a `queue.Queue` with `after()`; no other thread touches a widget |
| Export | Builds PNG, draw.io, Markdown, PDF, Word and HTML files in the background |
| OCR | Reads the text of a picture for Smart blur; copying builds its image off the UI thread |

On Windows 10 version 2004 and later the bar is excluded from screen capture. If that
is unavailable, it hides for a moment during each capture. To force hiding, run
`python main.py --always-hide`.

## Limitations

- Clicks inside programs running **as administrator** are only seen if ClickWeft also
  runs as administrator. UAC prompts on the secure desktop cannot be captured.
- Only keyboard *shortcuts* create steps (see above); typing and scrolling do not.
- Automatic captions are best effort: they depend on what the clicked program tells Windows.
- The Windows clipboard holds the image as a bitmap and as PNG; very large flowcharts are
  copied at a reduced size.
- Protected video content may appear black.
- Live blur behind the bar needs Windows 10 version 2004 or later. Older systems get a
  still glass look instead.
- Unsigned PyInstaller executables that watch the mouse may trigger SmartScreen or
  antivirus warnings. Publishing checksums, or code signing, helps users verify releases.

## Privacy and responsible use

Screenshots can contain passwords, messages and personal data. ClickWeft installs global
mouse and keyboard hooks to do its job, which is also why antivirus tools sometimes warn about
it; the source is here for you to check. The keyboard hook only reports shortcuts (see above)
and keeps no record of typed text. Pause while handling sensitive screens, and review a journey before sharing it. Captures are stored in your `%TEMP%`
folder and deleted when you close the editor or the app (a crash may leave them behind
in a `clickweft-*` folder). The only thing ClickWeft keeps between sessions is the width of the
preview pane, in `settings.json` under `%APPDATA%\ClickWeft`; no captures, captions or
other content, and nothing is ever sent anywhere. Only record people who have agreed to it.

## Contributing

Issues and pull requests are welcome. Please keep changes small and focused, run
`python -m unittest discover -s tests` before sending one (on Linux, prefix it with
`xvfb-run -a`), and read [`readme_for_ai.md`](readme_for_ai.md), which explains the
architecture, the threading rules and the traps to avoid.

## License

Released under the [MIT License](LICENSE). © 2026 ClickWeft contributors.
Third-party libraries keep their own licences (note that `pynput` is LGPL-3.0).

"""Copy an image to the Windows clipboard.

Two formats are offered, so that every kind of program can paste it: the classic
``CF_DIB`` bitmap (Paint, older programs) and the registered ``PNG`` format
(browsers, Office, chat applications), which keeps the picture exact.

The work is split in two so the interface never stalls on a large flowchart:
``prepare`` does the slow encoding and may run on any thread, ``put`` only moves
bytes into the clipboard and must run on the thread that owns the window.
Nothing here uses the network.
"""

from __future__ import annotations

import ctypes
import io
import sys
import time

from PIL import Image

IS_WINDOWS = sys.platform == "win32"
CF_DIB = 8
GMEM_MOVEABLE = 0x0002
OPEN_TRIES, OPEN_PAUSE = 10, 0.03  # another program may hold the clipboard for a moment

if IS_WINDOWS:
    from ctypes import wintypes

    # Private DLL handles, so these argtypes never clash with other modules' (or pynput's).
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _user32.OpenClipboard.argtypes, _user32.OpenClipboard.restype = [wintypes.HWND], wintypes.BOOL
    _user32.CloseClipboard.restype = wintypes.BOOL
    _user32.EmptyClipboard.restype = wintypes.BOOL
    _user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    _user32.SetClipboardData.restype = wintypes.HANDLE
    _user32.GetClipboardData.argtypes, _user32.GetClipboardData.restype = [wintypes.UINT], wintypes.HANDLE
    _user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    _user32.RegisterClipboardFormatW.restype = wintypes.UINT
    _kernel32.GlobalAlloc.argtypes, _kernel32.GlobalAlloc.restype = [wintypes.UINT, ctypes.c_size_t], wintypes.HGLOBAL
    _kernel32.GlobalLock.argtypes, _kernel32.GlobalLock.restype = [wintypes.HGLOBAL], wintypes.LPVOID
    _kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalSize.argtypes, _kernel32.GlobalSize.restype = [wintypes.HGLOBAL], ctypes.c_size_t
    _kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]


def available() -> bool:
    return IS_WINDOWS


def prepare(image: Image.Image) -> dict[str, bytes]:
    """Encode the image in both clipboard formats. Slow for big images: call it off the UI thread."""
    image = image.convert("RGB")
    bitmap = io.BytesIO()
    image.save(bitmap, "BMP")
    png = io.BytesIO()
    image.save(png, "PNG", compress_level=3)
    return {"dib": bitmap.getvalue()[14:], "png": png.getvalue()}  # a DIB is a BMP minus its file header


def _store(fmt: int, data: bytes) -> None:
    handle = _kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if not handle:
        raise MemoryError("Not enough memory to copy the image.")
    pointer = _kernel32.GlobalLock(handle)
    if not pointer:
        _kernel32.GlobalFree(handle)
        raise MemoryError("Not enough memory to copy the image.")
    ctypes.memmove(pointer, data, len(data))
    _kernel32.GlobalUnlock(handle)
    if not _user32.SetClipboardData(fmt, handle):
        error = ctypes.get_last_error()
        _kernel32.GlobalFree(handle)  # the clipboard only takes over a handle it accepted
        raise OSError(f"Windows refused the clipboard data (error {error}).")


def put(formats: dict[str, bytes], owner: int | None = None) -> None:
    """Replace the clipboard contents. ``owner`` is a window handle (the editor's)."""
    if not IS_WINDOWS:
        raise OSError("Copying to the clipboard is only available on Windows.")
    for _ in range(OPEN_TRIES):
        if _user32.OpenClipboard(owner):
            break
        time.sleep(OPEN_PAUSE)
    else:
        raise OSError("The clipboard is in use by another program. Please try again.")
    try:
        _user32.EmptyClipboard()
        _store(CF_DIB, formats["dib"])
        try:
            _store(_user32.RegisterClipboardFormatW("PNG"), formats["png"])
        except OSError:
            pass  # the bitmap alone is enough for most programs
    finally:
        _user32.CloseClipboard()


def read_dib(owner: int | None = None) -> bytes | None:
    """The bitmap currently on the clipboard (used by the self-test)."""
    if not IS_WINDOWS or not _user32.OpenClipboard(owner):
        return None
    try:
        handle = _user32.GetClipboardData(CF_DIB)
        if not handle:
            return None
        pointer = _kernel32.GlobalLock(handle)
        try:
            return ctypes.string_at(pointer, _kernel32.GlobalSize(handle))
        finally:
            _kernel32.GlobalUnlock(handle)
    finally:
        _user32.CloseClipboard()


def copy_image(image: Image.Image, owner: int | None = None) -> None:
    put(prepare(image), owner)

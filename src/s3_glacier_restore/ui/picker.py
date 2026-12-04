"""Native folder picker with a headless-safe lazy import."""

from __future__ import annotations

import sys


def _pick_windows() -> str | None:
    """Native shell folder dialog, safe to call from the HTTP worker thread."""
    import ctypes
    from ctypes import wintypes

    class BROWSEINFOW(ctypes.Structure):
        _fields_ = [
            ("hwndOwner", wintypes.HWND),
            ("pidlRoot", ctypes.c_void_p),
            ("pszDisplayName", wintypes.LPWSTR),
            ("lpszTitle", wintypes.LPCWSTR),
            ("ulFlags", wintypes.UINT),
            ("lpfn", ctypes.c_void_p),
            ("lParam", wintypes.LPARAM),
            ("iImage", ctypes.c_int),
        ]

    ole32 = ctypes.windll.ole32
    shell32 = ctypes.windll.shell32
    user32 = ctypes.windll.user32

    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = wintypes.LONG
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    ole32.CoTaskMemFree.restype = None
    shell32.SHBrowseForFolderW.argtypes = [ctypes.POINTER(BROWSEINFOW)]
    shell32.SHBrowseForFolderW.restype = ctypes.c_void_p
    shell32.SHGetPathFromIDListW.argtypes = [ctypes.c_void_p, wintypes.LPWSTR]
    shell32.SHGetPathFromIDListW.restype = wintypes.BOOL
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND

    # S_OK/S_FALSE means this call owns a COM initialization on this thread.
    coinit = ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
    try:
        display_name = ctypes.create_unicode_buffer(260)
        info = BROWSEINFOW()
        info.hwndOwner = user32.GetForegroundWindow() or None
        info.pidlRoot = None
        info.pszDisplayName = ctypes.cast(display_name, wintypes.LPWSTR)
        info.lpszTitle = "Selecione a pasta de destino"
        # RETURNONLYFSDIRS | NEWDIALOGSTYLE | EDITBOX
        info.ulFlags = 0x0001 | 0x0040 | 0x0010
        info.lpfn = None
        info.lParam = 0
        info.iImage = 0
        pidl = shell32.SHBrowseForFolderW(ctypes.byref(info))
        if not pidl:
            return None
        try:
            path = ctypes.create_unicode_buffer(32768)
            if not shell32.SHGetPathFromIDListW(pidl, path):
                return None
            return path.value or None
        finally:
            ole32.CoTaskMemFree(pidl)
    finally:
        if coinit in (0, 1):
            ole32.CoUninitialize()


def pick_folder() -> str | None:
    if sys.platform == "win32":
        return _pick_windows()
    from tkinter import Tk, filedialog

    root = Tk()
    root.withdraw()
    try:
        return filedialog.askdirectory() or None
    finally:
        root.destroy()

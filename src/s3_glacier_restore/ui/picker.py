"""Native folder picker with a headless-safe lazy import."""

from __future__ import annotations

import sys

_CLSID_FILE_OPEN_DIALOG = "DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7"
_IID_FILE_OPEN_DIALOG = "D57C7288-D4AD-4768-BE02-9D969532D960"
_SIGDN_FILESYSPATH = 0x80058000
_FOS_PICKFOLDERS = 0x00000020
_FOS_FORCEFILESYSTEM = 0x00000040
_FOS_NOCHANGEDIR = 0x00000008
_FOS_PATHMUSTEXIST = 0x00000800
_CLSCTX_INPROC_SERVER = 1


def _hresult(value: int) -> str:
    return f"0x{value & 0xFFFFFFFF:08X}"


def _pick_windows() -> str | None:
    """Modern Windows folder dialog (IFileOpenDialog), safe from a worker thread."""
    import ctypes
    import uuid
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    def _guid(value: str) -> GUID:
        return GUID.from_buffer_copy(uuid.UUID(value).bytes_le)

    def _method(
        ptr: ctypes.c_void_p, index: int, restype: type, *argtypes: type
    ) -> ctypes._CFuncPtr:
        vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        prototype = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
        return prototype(vtable[index])

    ole32 = ctypes.windll.ole32
    user32 = ctypes.windll.user32

    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = wintypes.LONG
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(GUID),
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    ole32.CoCreateInstance.restype = wintypes.LONG
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    ole32.CoTaskMemFree.restype = None
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND

    coinit = ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
    dialog = ctypes.c_void_p()
    item = ctypes.c_void_p()
    try:
        hr = ole32.CoCreateInstance(
            ctypes.byref(_guid(_CLSID_FILE_OPEN_DIALOG)),
            None,
            _CLSCTX_INPROC_SERVER,
            ctypes.byref(_guid(_IID_FILE_OPEN_DIALOG)),
            ctypes.byref(dialog),
        )
        if hr < 0 or not dialog:
            raise RuntimeError(f"IFileOpenDialog CoCreateInstance: {_hresult(hr)}")

        set_options = _method(dialog, 9, wintypes.LONG, wintypes.DWORD)
        options = _FOS_PICKFOLDERS | _FOS_FORCEFILESYSTEM | _FOS_PATHMUSTEXIST | _FOS_NOCHANGEDIR
        if set_options(dialog, options) < 0:
            raise RuntimeError("IFileOpenDialog SetOptions falhou")

        set_title = _method(dialog, 17, wintypes.LONG, wintypes.LPCWSTR)
        set_title(dialog, "Selecione a pasta de destino")
        set_ok = _method(dialog, 18, wintypes.LONG, wintypes.LPCWSTR)
        set_ok(dialog, "Selecionar pasta")

        show = _method(dialog, 3, wintypes.LONG, wintypes.HWND)
        if show(dialog, user32.GetForegroundWindow() or None) < 0:
            return None  # cancel (HRESULT_FROM_WIN32(ERROR_CANCELLED))

        get_result = _method(dialog, 20, wintypes.LONG, ctypes.POINTER(ctypes.c_void_p))
        if get_result(dialog, ctypes.byref(item)) < 0 or not item:
            raise RuntimeError("IFileOpenDialog GetResult falhou")

        get_name = _method(item, 5, wintypes.LONG, ctypes.c_int, ctypes.POINTER(ctypes.c_wchar_p))
        name = ctypes.c_wchar_p()
        if get_name(item, _SIGDN_FILESYSPATH, ctypes.byref(name)) < 0 or not name.value:
            raise RuntimeError("IShellItem GetDisplayName falhou")
        path = name.value
        ole32.CoTaskMemFree(ctypes.cast(name, ctypes.c_void_p))
        return path
    finally:
        if item:
            _method(item, 2, ctypes.c_ulong)(item)
        if dialog:
            _method(dialog, 2, ctypes.c_ulong)(dialog)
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

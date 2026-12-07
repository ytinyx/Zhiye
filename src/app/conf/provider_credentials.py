"""Protect provider credentials with the current Windows user's DPAPI key."""

from base64 import b64decode, b64encode
import ctypes
from ctypes import wintypes
import sys


class _DataBlob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(wintypes.BYTE))]


def _transform(data: bytes, *, encrypt: bool) -> bytes:
    if sys.platform != "win32":
        raise OSError("仅 Windows 支持加密保存模型供应商。")

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    transform = crypt32.CryptProtectData if encrypt else crypt32.CryptUnprotectData
    transform.argtypes = [
        ctypes.POINTER(_DataBlob),
        wintypes.LPCWSTR if encrypt else ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    transform.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel32.LocalFree.restype = wintypes.HLOCAL

    buffer = (wintypes.BYTE * len(data)).from_buffer_copy(data)
    source = _DataBlob(len(data), buffer)
    result = _DataBlob()
    ui_forbidden = 0x1
    if not transform(ctypes.byref(source), None, None, None, None, ui_forbidden, ctypes.byref(result)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        kernel32.LocalFree(ctypes.cast(result.data, wintypes.HLOCAL))


def protect_api_key(api_key: str) -> str:
    return b64encode(_transform(api_key.encode("utf-8"), encrypt=True)).decode("ascii")


def unprotect_api_key(protected: str) -> str:
    return _transform(b64decode(protected, validate=True), encrypt=False).decode("utf-8")

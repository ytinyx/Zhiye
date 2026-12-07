"""Run the isolated Chromium app window that owns a Zhiye session."""

from collections.abc import Callable
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import subprocess
import time

import psutil


BROWSER_PROFILE_ROOT = Path(__file__).resolve().parents[1] / ".data" / "browser"


def find_browser() -> Path:
    if os.name != "nt":
        raise OSError("The Zhiye app window requires Windows.")

    import winreg

    for executable, installation in (
        ("msedge.exe", "Microsoft/Edge/Application"),
        ("chrome.exe", "Google/Chrome/Application"),
    ):
        app_path = rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{executable}"
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                candidate = Path(os.path.expandvars(winreg.QueryValue(hive, app_path)).strip('"'))
            except OSError:
                continue
            if candidate.is_file():
                return candidate
        for variable in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            if directory := os.getenv(variable):
                candidate = Path(directory) / installation / executable
                if candidate.is_file():
                    return candidate
    raise FileNotFoundError("Install Microsoft Edge or Google Chrome to open Zhiye.")


def _window_api():
    user32 = ctypes.WinDLL("user32")
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = (callback_type, wintypes.LPARAM)
    user32.EnumWindows.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.IsWindowVisible.argtypes = (wintypes.HWND,)
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user32.GetClassNameW.restype = ctypes.c_int
    return user32, callback_type


def _window_process_id(user32, window):
    process_id = wintypes.DWORD()
    user32.GetWindowThreadProcessId(window, ctypes.byref(process_id))
    return process_id.value


def _find_window(user32, callback_type, process_id):
    window = None
    class_name = ctypes.create_unicode_buffer(64)

    @callback_type
    def visit(candidate, _):
        nonlocal window
        if _window_process_id(user32, candidate) != process_id or not user32.IsWindowVisible(candidate):
            return True
        user32.GetClassNameW(candidate, class_name, len(class_name))
        if class_name.value == "Chrome_WidgetWin_1":
            window = candidate
            return False
        return True

    user32.EnumWindows(visit, 0)
    return window


def _find_browser_process(executable: Path, profile_flag: str, app_flag: str, started_at: float):
    for candidate in psutil.process_iter(["name"]):
        if (candidate.info["name"] or "").lower() != executable.name.lower():
            continue
        try:
            # Edge may relaunch itself under a new PID before opening any window.
            if candidate.create_time() < started_at:
                continue
            arguments = candidate.cmdline()
            if profile_flag in arguments and app_flag in arguments:
                return candidate
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return None


def run_browser_window(
    executable: Path,
    url: str,
    *,
    on_open: Callable[[], None] | None = None,
    profile_directory: Path | None = None,
) -> None:
    """Open the app and return when its original window closes."""
    user32, callback_type = _window_api()
    # Keep Chromium storage across launches so Zhiye can reopen its chat history.
    profile = profile_directory or BROWSER_PROFILE_ROOT / executable.stem.lower()
    profile.mkdir(parents=True, exist_ok=True)
    profile_flag = f"--user-data-dir={profile.resolve()}"
    app_flag = f"--app={url}"
    started_at = time.time()
    # The workspace is a local app, so browser extensions must not inject UI or open tabs.
    launcher = subprocess.Popen(
        [
            str(executable), profile_flag, app_flag,
            "--no-first-run", "--no-default-browser-check",
            "--disable-background-mode", "--disable-extensions",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    browser = None
    try:
        deadline = time.monotonic() + 20
        while launcher.poll() in (None, 0) and time.monotonic() < deadline:
            browser = _find_browser_process(executable, profile_flag, app_flag, started_at)
            if browser is not None:
                window = _find_window(user32, callback_type, browser.pid)
                if window is not None:
                    break
            time.sleep(0.1)
        else:
            raise RuntimeError(f"{executable.name} did not open the Zhiye window.")

        if on_open is not None:
            on_open()
        while _window_process_id(user32, window) == browser.pid:
            time.sleep(0.2)
    finally:
        if browser is not None and browser.pid != launcher.pid:
            try:
                browser.wait(timeout=5)
            except psutil.TimeoutExpired:
                browser.terminate()
                browser.wait(timeout=5)
            except psutil.NoSuchProcess:
                pass
        try:
            launcher.wait(timeout=5)
        except subprocess.TimeoutExpired:
            launcher.terminate()
            launcher.wait()

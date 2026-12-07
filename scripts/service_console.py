"""Request shutdown of a process tree that owns a private Windows console."""

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import subprocess
import sys

import psutil


def interrupt_service(pid: int, processes: list[psutil.Process], timeout: float) -> None:
    if not ctypes.windll.kernel32.GetConsoleCP():
        _interrupt_service(pid, processes, timeout)
        return

    # Windows only allows a process to attach to one console at a time.
    command = [sys.executable, str(Path(__file__).resolve()), str(pid), str(timeout)]
    for process in processes:
        try:
            command.extend((str(process.pid), str(process.create_time())))
        except psutil.NoSuchProcess:
            continue
    try:
        subprocess.run(
            command, creationflags=subprocess.DETACHED_PROCESS, timeout=timeout + 5,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired):
        # The launcher still checks for surviving processes after the attempt.
        pass


def _interrupt_service(pid: int, processes: list[psutil.Process], timeout: float) -> None:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.AttachConsole.argtypes = (wintypes.DWORD,)
    kernel.GetConsoleProcessList.argtypes = (ctypes.POINTER(wintypes.DWORD), wintypes.DWORD)
    kernel.GetConsoleProcessList.restype = wintypes.DWORD
    kernel.SetConsoleCtrlHandler.argtypes = (ctypes.c_void_p, wintypes.BOOL)
    kernel.GenerateConsoleCtrlEvent.argtypes = (wintypes.DWORD, wintypes.DWORD)

    if not any(process.pid == pid and process.is_running() for process in processes):
        return
    if not kernel.AttachConsole(pid):
        return
    try:
        supervisor = os.getpid()
        allowed = {process.pid for process in processes} | {supervisor}
        console_pids = (wintypes.DWORD * len(allowed))()
        count = kernel.GetConsoleProcessList(console_pids, len(console_pids))
        if not 0 < count <= len(console_pids):
            return
        members = set(console_pids[:count])
        if pid not in members or supervisor not in members or not members <= allowed:
            return
        # Ctrl+C applies to the whole console. Ignore it only in the supervisor.
        if kernel.SetConsoleCtrlHandler(None, True) and kernel.GenerateConsoleCtrlEvent(0, 0):
            psutil.wait_procs(processes, timeout=timeout)
    finally:
        kernel.FreeConsole()


if __name__ == "__main__":
    # A Windows virtual environment can start its Python child with a console.
    ctypes.windll.kernel32.FreeConsole()
    pid, timeout, *identities = sys.argv[1:]
    processes = []
    for process_id, created in zip(identities[::2], identities[1::2], strict=True):
        try:
            process = psutil.Process(int(process_id))
            if process.create_time() == float(created):
                processes.append(process)
        except psutil.NoSuchProcess:
            continue
    _interrupt_service(int(pid), processes, float(timeout))

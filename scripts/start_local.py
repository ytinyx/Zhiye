"""Start Zhiye and its local Windows services."""

import argparse
from collections.abc import Callable
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import ctypes
from dataclasses import dataclass, field
from datetime import datetime
import errno
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

from dotenv import dotenv_values
import psutil


if __package__:
    from .service_console import interrupt_service
else:
    from service_console import interrupt_service


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / ".data"
RUNTIME = DATA / "runtime"
LOGS = ROOT / "logs"
HOST = "127.0.0.1"
APPS = {"query", "import"}
NAMES = ("mongodb", "milvus", "minio", "query", "import")
WORKSPACE_URL = f"http://{HOST}:8001/chat.html"


@dataclass
class Service:
    name: str
    port: int
    command: list[str]
    environment: dict[str, str] = field(default_factory=dict)

    @property
    def record(self):
        return RUNTIME / f"{self.name}.json"

    @property
    def log(self):
        return LOGS / f"local-{self.name}.log"


def services(config):
    scripts = Path(sys.executable).parent
    python = scripts / "python.exe"
    specs = {
        "mongodb": Service("mongodb", 27017, [
            str(DATA / "bin" / "mongod.exe"), "--bind_ip", HOST, "--port", "27017",
            "--dbpath", str(DATA / "mongodb"),
        ]),
        "milvus": Service("milvus", 19530, [
            str(scripts / "milvus-lite.exe"), "server", "--data-dir",
            str(DATA / "milvus"), "--host", HOST, "--port", "19530",
        ]),
        "minio": Service("minio", 9000, [
            str(DATA / "bin" / "minio.exe"), "server", str(DATA / "minio"),
            "--address", f"{HOST}:9000", "--console-address", f"{HOST}:9001",
        ], {
            "MINIO_ROOT_USER": config.get("MINIO_ACCESS_KEY") or "",
            "MINIO_ROOT_PASSWORD": config.get("MINIO_SECRET_KEY") or "",
        }),
    }
    modules = {
        "query": (8001, "app.query_process.api.query_service:app"),
        "import": (8002, "app.import_process.api.file_import_service:app"),
    }
    for name, (port, module) in modules.items():
        specs[name] = Service(name, port, [
            str(python), "-u", "-m", "uvicorn", module, "--app-dir", str(ROOT / "src"),
            "--host", HOST, "--port", str(port),
        ])
    return specs


def is_listening(port):
    try:
        with socket.create_connection((HOST, port), timeout=0.3):
            return True
    except OSError:
        return False


def recorded_process(service):
    try:
        record = json.loads(service.record.read_text(encoding="utf-8"))
        process = psutil.Process(record["pid"])
        if process.create_time() == record["created"]:
            return process
    except (OSError, ValueError, KeyError, psutil.Error):
        pass
    return None


def owned_listener(service, process):
    if process is None or not process.is_running():
        return None
    pids = {process.pid, *(child.pid for child in process.children(recursive=True))}
    return next((
        connection.pid
        for connection in psutil.net_connections(kind="tcp")
        if connection.pid in pids
        and connection.status == psutil.CONN_LISTEN
        and connection.laddr.port == service.port
    ), None)


def stop_service(service, process):
    if not process.is_running():
        return
    children = []
    for child in process.children(recursive=True):
        try:
            if child.name().lower() != "conhost.exe":
                children.append(child)
        except psutil.NoSuchProcess:
            continue
    processes = [*reversed(children), process]
    interrupt_service(owned_listener(service, process) or process.pid, processes, timeout=8)
    survivors = [member for member in processes if member.is_running()]
    if survivors:
        print(f"{service.name}: stopping processes still running")
    for member in survivors:
        try:
            member.terminate()
        except psutil.NoSuchProcess:
            continue
    _, alive = psutil.wait_procs(survivors, timeout=8)
    if alive:
        raise RuntimeError(f"{service.name} did not stop")
    print(f"{service.name}: stopped")


def restart_app(service):
    process = recorded_process(service)
    if process is not None:
        stop_service(service, process)


def start_service(service):
    if is_listening(service.port):
        if owned_listener(service, recorded_process(service)) is None:
            raise RuntimeError(f"{service.name} port {service.port} is in use by another process")
        print(f"{service.name}: already listening on {HOST}:{service.port}")
        return
    if not Path(service.command[0]).is_file():
        raise FileNotFoundError(service.command[0])
    if any(not value for value in service.environment.values()):
        raise RuntimeError(f"{service.name} credentials are missing from .env")
    env = os.environ | service.environment | {
        "PYTHONUTF8": "1",
        "NO_PROXY": ",".join(dict.fromkeys(filter(None, [os.getenv("NO_PROXY"), HOST, "localhost"]))),
    }
    with service.log.open("ab") as log:
        process = subprocess.Popen(
            service.command, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
            stdout=log, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    try:
        identity = psutil.Process(process.pid)
        created = identity.create_time()
    except psutil.NoSuchProcess as exc:
        raise RuntimeError(f"{service.name} exited. See {service.log}") from exc
    try:
        service.record.write_text(json.dumps({"pid": process.pid, "created": created}), encoding="utf-8")
    except OSError:
        stop_service(service, identity)
        raise
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"{service.name} exited. See {service.log}")
        if is_listening(service.port) and owned_listener(service, identity) is not None:
            print(f"{service.name}: listening on {HOST}:{service.port}")
            return
        time.sleep(0.4)
    raise TimeoutError(f"{service.name} did not start listening. See {service.log}")


@contextmanager
def workspace_lock():
    import msvcrt

    with (RUNTIME / "workspace.lock").open("a+b") as lock:
        lock.seek(0, os.SEEK_END)
        if not lock.tell():
            lock.write(b"\0")
            lock.flush()
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            if error.errno != errno.EACCES:
                raise
            yield False
            return
        try:
            yield True
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def run_workspace(specs, open_window: Callable[[Callable[[], None]], None]):
    processes = {}
    newly_started = set()
    window_opened = False

    def on_open():
        nonlocal window_opened
        window_opened = True
        print("Workspace window opened")

    try:
        for name in NAMES:
            service = specs[name]
            previous = recorded_process(service)
            try:
                start_service(service)
            finally:
                current = recorded_process(service)
                if current is not None and current != previous:
                    processes[name] = current
                    newly_started.add(name)
            if current is None:
                raise RuntimeError(f"{name} exited during startup")
            processes[name] = current
        open_window(on_open)
        if window_opened:
            print("Workspace window closed")
    finally:
        errors = []
        for name in reversed(NAMES):
            if name in processes and (window_opened or name in newly_started):
                try:
                    stop_service(specs[name], processes[name])
                except (OSError, RuntimeError, psutil.Error) as error:
                    errors.append(f"{name}: {error}")
        if errors:
            message = "Some services could not be stopped: " + ", ".join(errors)
            if original_error := sys.exception():
                original_error.add_note(message)
            else:
                raise RuntimeError(message)


def launch_workspace():
    if __package__:
        from .workspace_browser import find_browser, run_browser_window
    else:
        from workspace_browser import find_browser, run_browser_window

    prepare_local_directories()
    with workspace_lock() as acquired:
        if not acquired:
            return
        with (LOGS / "local-workspace.log").open("a", encoding="utf-8", buffering=1) as log:
            with redirect_stdout(log), redirect_stderr(log):
                print(f"\n{datetime.now().isoformat(timespec='seconds')} Starting Zhiye workspace")
                executable = find_browser()
                run_workspace(
                    local_services(),
                    lambda on_open: run_browser_window(executable, WORKSPACE_URL, on_open=on_open),
                )


def prepare_local_directories():
    for directory in (RUNTIME, LOGS, DATA / "mongodb", DATA / "milvus", DATA / "minio"):
        directory.mkdir(parents=True, exist_ok=True)


def local_services():
    env = ROOT / ".env"
    if not env.is_file():
        raise FileNotFoundError("请先复制 .env.example 为 .env，并填写配置。")
    return services(dotenv_values(env))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", choices=NAMES, action="append", help="Start only the selected service")
    parser.add_argument("--restart-apps", action="store_true", help="Restart Zhiye's API processes")
    parser.add_argument("--workspace", action="store_true", help="Keep local services running while the Zhiye window is open")
    args = parser.parse_args()
    if args.workspace:
        if args.only or args.restart_apps:
            parser.error("--workspace starts and stops the complete local workspace")
        try:
            launch_workspace()
        except (OSError, RuntimeError, psutil.Error) as error:
            details = "\n".join([str(error), *getattr(error, "__notes__", [])])
            try:
                with (LOGS / "local-workspace.log").open("a", encoding="utf-8") as log:
                    print(details, file=log)
            except OSError:
                pass
            ctypes.windll.user32.MessageBoxW(
                None, f"{details}\n\n启动日志\n{LOGS / 'local-workspace.log'}", "知页 · 启动器", 0x10,
            )
            return 1
        return 0
    try:
        specs = local_services()
        prepare_local_directories()
        for name in NAMES:
            if args.only and name not in args.only:
                continue
            if args.restart_apps and name in APPS:
                restart_app(specs[name])
            start_service(specs[name])
    except (RuntimeError, OSError, psutil.Error) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    sys.exit(main())

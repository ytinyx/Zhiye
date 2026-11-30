"""Start Zhiye and its local Windows services."""

import argparse
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

from dotenv import dotenv_values
import psutil


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / ".data"
RUNTIME = DATA / "runtime"
LOGS = ROOT / "logs"
HOST = "127.0.0.1"
APPS = {"query", "import"}
NAMES = ("mongodb", "milvus", "minio", "query", "import")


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
            sys.executable, "-u", "-m", "uvicorn", module, "--app-dir", str(ROOT / "src"),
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


def restart_app(service):
    process = recorded_process(service)
    if process is None:
        return
    children = process.children(recursive=True)
    for child in reversed(children):
        child.terminate()
    process.terminate()
    _, alive = psutil.wait_procs([*children, process], timeout=8)
    if alive:
        raise RuntimeError(f"{service.name} did not stop")


def start_service(service):
    if is_listening(service.port):
        if recorded_process(service) is None:
            raise RuntimeError(f"{service.name} port {service.port} is already in use")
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
        created = psutil.Process(process.pid).create_time()
    except psutil.NoSuchProcess as exc:
        raise RuntimeError(f"{service.name} exited. See {service.log}") from exc
    service.record.write_text(json.dumps({"pid": process.pid, "created": created}), encoding="utf-8")
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"{service.name} exited. See {service.log}")
        if is_listening(service.port):
            print(f"{service.name}: listening on {HOST}:{service.port}")
            return
        time.sleep(0.4)
    raise TimeoutError(f"{service.name} did not start listening. See {service.log}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", choices=NAMES, action="append", help="Start only the selected service")
    parser.add_argument("--restart-apps", action="store_true", help="Restart Zhiye's API processes")
    args = parser.parse_args()
    if not (ROOT / ".env").is_file():
        parser.error("Zhiye requires a .env file. Copy .env.example and fill in your settings.")
    for directory in (RUNTIME, LOGS, DATA / "mongodb", DATA / "milvus", DATA / "minio"):
        directory.mkdir(parents=True, exist_ok=True)
    specs = services(dotenv_values(ROOT / ".env"))
    try:
        for name in NAMES:
            if args.only and name not in args.only:
                continue
            if args.restart_apps and name in APPS:
                restart_app(specs[name])
            start_service(specs[name])
    except (RuntimeError, OSError, psutil.Error) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()

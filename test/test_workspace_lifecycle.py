import os
from pathlib import Path
import subprocess
import sys
from textwrap import dedent
from unittest.mock import Mock, patch

import pytest

from scripts import start_local, workspace_browser


def simulate_services(existing=(), failing_service=None):
    services = {name: start_local.Service(name, 0, []) for name in start_local.NAMES}
    records = {name: object() for name in existing}
    stopped = []

    def start(service):
        records.setdefault(service.name, object())
        if service.name == failing_service:
            raise TimeoutError(service.name)

    def stop(service, process):
        assert records[service.name] is process
        stopped.append(service.name)

    patches = (
        patch.object(start_local, "recorded_process", side_effect=lambda service: records.get(service.name)),
        patch.object(start_local, "start_service", side_effect=start),
        patch.object(start_local, "stop_service", side_effect=stop),
    )
    return services, stopped, patches


def test_workspace_stops_project_services_in_reverse_order_after_close():
    services, stopped, (records, start, stop) = simulate_services(existing=("mongodb", "query"))

    def open_window(on_open):
        on_open()
        assert stopped == []

    with records, start, stop:
        start_local.run_workspace(services, open_window)

    assert stopped == ["import", "query", "minio", "milvus", "mongodb"]


def test_failed_start_rolls_back_new_processes_and_leaves_existing_ones():
    services, stopped, (records, start, stop) = simulate_services(existing=("mongodb",), failing_service="minio")

    def open_window(_):
        pytest.fail("The window should not open if service startup failed")

    with records, start, stop, pytest.raises(TimeoutError, match="minio"):
        start_local.run_workspace(services, open_window)

    assert stopped == ["minio", "milvus"]


def test_failed_window_start_leaves_previously_running_services_available():
    services, stopped, (records, start, stop) = simulate_services(existing=("query",))

    def open_window(_):
        raise OSError("Could not open a browser")

    with records, start, stop, pytest.raises(OSError, match="browser"):
        start_local.run_workspace(services, open_window)

    assert stopped == ["import", "minio", "milvus", "mongodb"]


def test_workspace_browser_disables_extensions_in_its_own_profile(tmp_path):
    profile = tmp_path / "profile"
    launcher = Mock(pid=10)
    launcher.poll.return_value = None
    with (
        patch.object(workspace_browser, "_window_api", return_value=(None, None)),
        patch.object(workspace_browser, "_find_browser_process", return_value=launcher),
        patch.object(workspace_browser, "_find_window", return_value=1),
        patch.object(workspace_browser, "_window_process_id", return_value=0),
        patch.object(workspace_browser.subprocess, "Popen", return_value=launcher) as launch,
    ):
        workspace_browser.run_browser_window(
            tmp_path / "msedge.exe", "http://127.0.0.1:8001/chat.html", profile_directory=profile,
        )

    command = launch.call_args.args[0]
    assert "--disable-extensions" in command
    assert f"--user-data-dir={profile.resolve()}" in command


@pytest.mark.skipif(os.name != "nt", reason="Requires Windows consoles")
def test_launcher_with_a_console_interrupts_a_service_gracefully(tmp_path):
    service = tmp_path / "service.py"
    service.write_text(dedent("""
        import os
        from pathlib import Path
        import signal
        import time

        def stop(*_):
            Path('stopped').touch()
            raise SystemExit(0)

        signal.signal(signal.SIGINT, stop)
        Path('ready').write_text(str(os.getpid()))
        time.sleep(30)
    """), encoding="utf-8")
    supervisor = dedent("""
        import ctypes
        from pathlib import Path
        import subprocess
        import sys
        import time

        import psutil
        from scripts.service_console import interrupt_service

        assert ctypes.windll.kernel32.GetConsoleCP()
        service = Path(sys.argv[1])
        child = subprocess.Popen(
            [sys.executable, str(service)], cwd=service.parent,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        process = psutil.Process(child.pid)
        try:
            ready = service.with_name('ready')
            deadline = time.monotonic() + 8
            while (not ready.is_file() or not ready.stat().st_size) and time.monotonic() < deadline:
                time.sleep(0.05)
            pid = int(ready.read_text())
            processes = [process, *(
                child for child in process.children(recursive=True) if child.name().lower() != 'conhost.exe'
            )]
            interrupt_service(pid, processes, timeout=5)
            assert service.with_name('stopped').is_file(), 'The service did not receive Ctrl+C'
            assert child.wait(timeout=3) == 0
        finally:
            if process.is_running():
                for descendant in reversed(process.children(recursive=True)):
                    descendant.terminate()
                process.terminate()
    """)
    startup = subprocess.STARTUPINFO()
    startup.dwFlags = subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = subprocess.SW_HIDE
    result = subprocess.run(
        [sys.executable, "-c", supervisor, str(service)],
        cwd=Path(start_local.__file__).resolve().parents[1],
        creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=startup,
        capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stderr

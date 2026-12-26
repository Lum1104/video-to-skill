import os
import queue
import socket
import subprocess
import sys
import threading
from contextlib import suppress
from pathlib import Path
from typing import Any, TextIO, cast

import pytest

from video_to_skill.bilibili_runtime import _install_command
from video_to_skill.errors import DependencyError
from video_to_skill.managed_process import start_managed_process


def _readline(stream: TextIO) -> str:
    result: queue.Queue[str] = queue.Queue()
    reader = threading.Thread(target=lambda: result.put(stream.readline()), daemon=True)
    reader.start()
    return result.get(timeout=10)


def test_managed_process_output_environment_and_closed_stdin(tmp_path: Path) -> None:
    process = start_managed_process(
        [
            sys.executable,
            "-c",
            "import os,sys; print(os.getcwd()); print(os.environ['PROCESS_TEST']); "
            "print(repr(sys.stdin.read())); print('stderr', file=sys.stderr, flush=True)",
        ],
        environment={**os.environ, "PROCESS_TEST": "managed"},
        cwd=tmp_path,
    )
    try:
        assert process.wait(timeout=10) == 0
        assert process.stdout is not None
        output = process.stdout.read()
        assert str(tmp_path) in output
        assert "managed\n" in output
        assert "''\n" in output
        assert "stderr\n" in output
    finally:
        process.stop_tree()
        if process.stdout is not None:
            process.stdout.close()
    assert process.poll() == 0
    process.stop_tree()


@pytest.mark.parametrize("parent_exits", [True, False])
def test_managed_process_cleans_descendants_after_parent_exit(
    tmp_path: Path, parent_exits: bool
) -> None:
    child = (
        "import socket,time; server=socket.socket(); server.bind(('127.0.0.1',0)); "
        "server.listen(1); print(server.getsockname()[1],flush=True); "
        "connection,address=server.accept(); connection.sendall(b'ready'); time.sleep(300)"
    )
    parent = (
        "import subprocess,sys,time; "
        f"subprocess.Popen([sys.executable,'-c',{child!r}],stdin=subprocess.DEVNULL); "
        + ("" if parent_exits else "time.sleep(300)")
    )
    process = start_managed_process(
        [sys.executable, "-c", parent], environment=dict(os.environ), cwd=tmp_path
    )
    try:
        assert process.stdout is not None
        port = int(_readline(process.stdout))
        with socket.create_connection(("127.0.0.1", port), timeout=10) as connection:
            assert connection.recv(5) == b"ready"
            if parent_exits:
                assert process.wait(timeout=10) == 0
            else:
                with pytest.raises(subprocess.TimeoutExpired):
                    process.wait(timeout=0.05)
            process.stop_tree()
            with suppress(ConnectionResetError):
                assert connection.recv(1) == b""
        assert process.poll() is not None
    finally:
        process.stop_tree()
        if process.stdout is not None:
            process.stdout.close()


def test_runtime_installer_records_real_process_failure(tmp_path: Path) -> None:
    log = tmp_path / "install.log"
    with pytest.raises(DependencyError, match="exit 7"):
        _install_command(
            [sys.executable, "-c", "print('installer output'); raise SystemExit(7)"],
            dict(os.environ),
            log,
        )
    assert log.read_text(encoding="utf-8").strip() == "installer output"


@pytest.mark.skipif(sys.platform != "win32", reason="Requires actual Windows Job Object APIs")
def test_windows_process_belongs_to_non_breakaway_kill_on_close_job(tmp_path: Path) -> None:
    if sys.platform == "win32":
        import win32job

        process = start_managed_process(
            [sys.executable, "-c", "import time; print('ready',flush=True); time.sleep(300)"],
            environment=dict(os.environ),
            cwd=tmp_path,
        )
        try:
            assert process.stdout is not None
            assert _readline(process.stdout) == "ready\n"
            native = cast(Any, process)
            assert win32job.IsProcessInJob(native._process_handle, native._job)
            limits = win32job.QueryInformationJobObject(
                native._job, win32job.JobObjectExtendedLimitInformation
            )
            assert limits["BasicLimitInformation"]["LimitFlags"] == (
                win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            )
        finally:
            process.stop_tree()
            if process.stdout is not None:
                process.stdout.close()

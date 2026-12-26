from __future__ import annotations

import math
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from contextlib import ExitStack, suppress
from pathlib import Path
from typing import Any, BinaryIO, Protocol, TextIO, cast


class ManagedProcess(Protocol):
    pid: int
    stdout: TextIO | None

    def poll(self) -> int | None: ...

    def wait(self, timeout: float | None = None) -> int: ...

    def stop_tree(self) -> None: ...


class _PosixProcess:
    def __init__(
        self,
        command: Sequence[str],
        environment: dict[str, str],
        cwd: Path | None,
        output: BinaryIO | None,
    ) -> None:
        self._process = subprocess.Popen(
            command,
            cwd=cwd,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=output if output is not None else subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
        )
        self.pid = self._process.pid
        self.stdout = cast(TextIO | None, self._process.stdout)
        self._stopped = False

    def poll(self) -> int | None:
        return self._process.poll()

    def wait(self, timeout: float | None = None) -> int:
        return self._process.wait(timeout=timeout)

    def stop_tree(self) -> None:
        if self._stopped:
            return
        if sys.platform != "win32":
            with suppress(ProcessLookupError):
                os.killpg(self.pid, signal.SIGKILL)
        self.wait(timeout=10)
        self._stopped = True


if sys.platform == "win32":
    import msvcrt

    import win32api
    import win32con
    import win32event
    import win32job
    import win32process

    _spawn_lock = threading.Lock()

    class _WindowsProcess:
        def __init__(
            self,
            command: Sequence[str],
            environment: dict[str, str],
            cwd: Path | None,
            output: BinaryIO | None,
        ) -> None:
            self.command = tuple(command)
            self.stdout: TextIO | None = None
            self._returncode: int | None = None
            self._process_handle: int | None = None
            self._job: Any = cast(Any, win32job).CreateJobObject(None, None)
            started = False
            try:
                limits = win32job.QueryInformationJobObject(
                    self._job, win32job.JobObjectExtendedLimitInformation
                )
                limits["BasicLimitInformation"]["LimitFlags"] = (
                    win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                )
                win32job.SetInformationJobObject(
                    self._job, win32job.JobObjectExtendedLimitInformation, limits
                )
                with _spawn_lock, ExitStack() as resources:
                    source = resources.enter_context(open(os.devnull, "rb"))
                    if output is None:
                        read_descriptor, write_descriptor = os.pipe()
                        resources.callback(os.close, write_descriptor)
                        self.stdout = os.fdopen(
                            read_descriptor, "r", encoding="utf-8", errors="replace"
                        )
                        output_descriptor = write_descriptor
                    else:
                        output_descriptor = output.fileno()
                    current = win32api.GetCurrentProcess()
                    input_handle = win32api.DuplicateHandle(
                        current,
                        msvcrt.get_osfhandle(source.fileno()),
                        current,
                        0,
                        True,
                        win32con.DUPLICATE_SAME_ACCESS,
                    )
                    resources.callback(win32api.CloseHandle, input_handle)
                    output_handle = win32api.DuplicateHandle(
                        current,
                        msvcrt.get_osfhandle(output_descriptor),
                        current,
                        0,
                        True,
                        win32con.DUPLICATE_SAME_ACCESS,
                    )
                    resources.callback(win32api.CloseHandle, output_handle)
                    startup = win32process.STARTUPINFO()
                    startup.dwFlags = win32con.STARTF_USESTDHANDLES
                    startup.hStdInput = input_handle
                    startup.hStdOutput = output_handle
                    startup.hStdError = output_handle
                    process_handle, thread_handle, process_id, _ = win32process.CreateProcess(
                        command[0],
                        subprocess.list2cmdline(command),
                        None,
                        None,
                        True,
                        win32process.CREATE_SUSPENDED
                        | win32process.CREATE_UNICODE_ENVIRONMENT
                        | win32process.CREATE_NO_WINDOW,
                        environment,
                        str(cwd) if cwd is not None else None,
                        startup,
                    )
                    self._process_handle = process_handle
                    self.pid = int(process_id)
                    resources.callback(win32api.CloseHandle, thread_handle)
                    win32job.AssignProcessToJobObject(self._job, process_handle)
                    if win32process.ResumeThread(thread_handle) != 1:
                        raise RuntimeError("Managed Windows process did not resume from suspension")
                started = True
            finally:
                if not started:
                    try:
                        if self._process_handle is not None:
                            win32process.TerminateProcess(self._process_handle, 1)
                            self.wait(timeout=10)
                    finally:
                        self._close_handles()
                        if self.stdout is not None:
                            self.stdout.close()

        def poll(self) -> int | None:
            if self._returncode is not None:
                return self._returncode
            if self._process_handle is None:
                raise RuntimeError("Managed Windows process handle is closed")
            result = win32event.WaitForSingleObject(self._process_handle, 0)
            if result == win32event.WAIT_TIMEOUT:
                return None
            if result != win32event.WAIT_OBJECT_0:
                raise RuntimeError("Managed Windows process wait failed")
            self._returncode = win32process.GetExitCodeProcess(self._process_handle)
            return self._returncode

        def wait(self, timeout: float | None = None) -> int:
            if self._returncode is not None:
                return self._returncode
            if self._process_handle is None:
                raise RuntimeError("Managed Windows process handle is closed")
            milliseconds = (
                win32event.INFINITE if timeout is None else max(0, math.ceil(timeout * 1000))
            )
            result = win32event.WaitForSingleObject(self._process_handle, milliseconds)
            if result == win32event.WAIT_TIMEOUT:
                if timeout is None:
                    raise RuntimeError("Managed Windows process infinite wait timed out")
                raise subprocess.TimeoutExpired(self.command, timeout)
            if result != win32event.WAIT_OBJECT_0:
                raise RuntimeError("Managed Windows process wait failed")
            self._returncode = win32process.GetExitCodeProcess(self._process_handle)
            return self._returncode

        def _close_handles(self) -> None:
            try:
                if self._job is not None:
                    win32api.CloseHandle(self._job)
                    self._job = None
            finally:
                if self._process_handle is not None:
                    win32api.CloseHandle(self._process_handle)
                    self._process_handle = None

        def stop_tree(self) -> None:
            if self._job is None:
                return
            try:
                win32job.TerminateJobObject(self._job, 1)
                self.wait(timeout=10)
                deadline = time.monotonic() + 10
                while win32job.QueryInformationJobObject(
                    self._job, win32job.JobObjectBasicAccountingInformation
                )["ActiveProcesses"]:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Managed Windows process tree did not terminate")
                    time.sleep(0.05)
            finally:
                self._close_handles()


def start_managed_process(
    command: Sequence[str],
    *,
    environment: dict[str, str],
    cwd: Path | None = None,
    output: BinaryIO | None = None,
) -> ManagedProcess:
    if not command:
        raise ValueError("Managed process command cannot be empty")
    if sys.platform == "win32":
        return _WindowsProcess(command, environment, cwd, output)
    return _PosixProcess(command, environment, cwd, output)

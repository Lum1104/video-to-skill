from __future__ import annotations

import json
import os
import re
import tempfile
import warnings
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from http.cookiejar import MozillaCookieJar
from pathlib import Path
from threading import Lock
from urllib.parse import urlparse

from video_to_skill import secure_fs
from video_to_skill.config import Settings
from video_to_skill.errors import ProcessingError
from video_to_skill.utils import (
    redact,
    require_program,
    run_command,
    stable_hash,
)

_AUTHENTICATED_HOSTS = ("youtube.com", "youtu.be", "bilibili.com", "b23.tv")
_BARE_BILIBILI_ID = re.compile(r"BV[A-Za-z0-9]{10}|av[1-9][0-9]*")
_MAX_COOKIE_JAR_BYTES = 64 * 1024 * 1024
_COOKIE_PARSE_LOCK = Lock()


def _cookie_probe_url(inputs: Sequence[str]) -> str | None:
    for locator in inputs:
        if _BARE_BILIBILI_ID.fullmatch(locator):
            return f"https://www.bilibili.com/video/{locator}"
        try:
            parsed = urlparse(locator)
        except ValueError:
            continue
        if parsed.scheme not in {"http", "https"}:
            continue
        host = (parsed.hostname or "").casefold()
        if any(host == allowed or host.endswith(f".{allowed}") for allowed in _AUTHENTICATED_HOSTS):
            return locator
    return None


def _secure_private_path(path: Path, mode: int) -> None:
    parent = secure_fs.open_directory(path.parent)
    try:
        secure_fs.chmod(path.name, mode, dir_fd=parent, directory=path.is_dir())
    finally:
        secure_fs.close_directory(parent)


def _write_private_file(path: Path, content: bytes) -> None:
    parent = secure_fs.open_directory(path.parent)
    try:
        flags = os.O_WRONLY
        if path.exists():
            secure_fs.chmod(path.name, 0o600, dir_fd=parent)
        else:
            flags |= os.O_CREAT | os.O_EXCL
        descriptor = secure_fs.open_file(path.name, flags, 0o600, dir_fd=parent)
        with os.fdopen(descriptor, "wb") as stream:
            stream.truncate(0)
            stream.write(content)
    finally:
        secure_fs.close_directory(parent)


def _export_browser_cookies(
    settings: Settings,
    *,
    probe_url: str,
    cookie_path: Path,
) -> None:
    browser = settings.cookies_from_browser
    if browser is None:
        raise ValueError("browser cookie export requires cookies_from_browser")
    _write_private_file(cookie_path, b"")
    host = (urlparse(probe_url).hostname or "").casefold()
    if host == "b23.tv" or host == "bilibili.com" or host.endswith(".bilibili.com"):
        from yt_dlp import parse_options
        from yt_dlp.cookies import extract_cookies_from_browser

        try:
            options = parse_options(["--ignore-config", "--cookies-from-browser", browser]).ydl_opts
            browser_name, profile, keyring, container = options["cookiesfrombrowser"]
            jar = extract_cookies_from_browser(
                browser_name, profile, keyring=keyring, container=container
            )
            jar.save(cookie_path)
        except (SystemExit, Exception) as exc:
            detail = redact(str(exc).strip())[-1200:]
            suffix = f" Details: {detail}" if detail else ""
            raise ProcessingError(
                "Could not create the temporary browser-cookie snapshot. "
                "Authorize the browser keychain once, provide a cookies.txt file, "
                f"or continue with public sources.{suffix}"
            ) from None
        if not cookie_path.is_file() or cookie_path.is_symlink() or cookie_path.stat().st_size == 0:
            raise ProcessingError("Could not create the authorized browser-cookie snapshot")
        if cookie_path.stat().st_size > _MAX_COOKIE_JAR_BYTES:
            raise ProcessingError("Browser-cookie snapshot exceeds the 64 MiB safety limit")
        _secure_private_path(cookie_path, 0o600)
        return
    require_program(settings.yt_dlp)
    result = run_command(
        [
            settings.yt_dlp,
            "--ignore-config",
            "--no-warnings",
            "--cookies-from-browser",
            browser,
            "--cookies",
            str(cookie_path),
            "--skip-download",
            "--ignore-errors",
            "--flat-playlist",
            "--playlist-end",
            "1",
            probe_url,
        ],
        timeout=settings.command_timeout_seconds,
        check=False,
        provenance_operation="snapshot-browser-cookies",
        provenance_outputs=[],
    )
    if not cookie_path.is_file() or cookie_path.is_symlink() or cookie_path.stat().st_size == 0:
        detail = redact((result.stderr or result.stdout).strip())[-1200:]
        suffix = f" Details: {detail}" if detail else ""
        raise ProcessingError(
            "Could not create the temporary browser-cookie snapshot. "
            "Authorize the browser keychain once, provide a cookies.txt file, "
            f"or continue with public sources.{suffix}"
        )
    if cookie_path.stat().st_size > _MAX_COOKIE_JAR_BYTES:
        raise ProcessingError("Browser-cookie snapshot exceeds the 64 MiB safety limit")
    _secure_private_path(cookie_path, 0o600)


def _snapshot_cookie_file(source: Path, destination: Path) -> None:
    resolved = source.expanduser().resolve()
    if not resolved.is_file():
        raise ProcessingError(f"Cookie file does not exist: {resolved}")
    size = resolved.stat().st_size
    if size == 0:
        raise ProcessingError("Cookie file is empty")
    if size > _MAX_COOKIE_JAR_BYTES:
        raise ProcessingError("Cookie file exceeds the 64 MiB safety limit")
    _write_private_file(destination, resolved.read_bytes())


@contextmanager
def browser_cookie_session(
    settings: Settings,
    inputs: Sequence[str],
) -> Iterator[Settings]:
    """Snapshot one cookie source, then reuse private jars for the full run."""

    if settings.cookies_from_browser is None and settings.cookies_file is None:
        yield settings
        return
    if settings._cookie_session_root is not None:
        yield settings
        return
    probe_url = _cookie_probe_url(inputs)
    if probe_url is None:
        yield settings
        return

    auth_root = settings.cache_root.expanduser().resolve() / ".authentication"
    auth_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    _secure_private_path(auth_root, 0o700)
    with tempfile.TemporaryDirectory(prefix="session-", dir=auth_root) as temporary:
        auth_directory = Path(temporary)
        _secure_private_path(auth_directory, 0o700)
        cookie_path = auth_directory / "cookies.txt"
        if settings.cookies_from_browser is not None:
            _export_browser_cookies(
                settings,
                probe_url=probe_url,
                cookie_path=cookie_path,
            )
        else:
            assert settings.cookies_file is not None
            _snapshot_cookie_file(settings.cookies_file, cookie_path)
        prepared = settings.model_copy(
            update={
                "cookies_from_browser": None,
                "cookies_file": cookie_path,
            }
        )
        prepared._authentication_cache_key = settings.authentication_cache_key
        prepared._cookie_session_root = auth_directory
        try:
            yield prepared
        finally:
            for retained_cookie in auth_directory.rglob("*.txt"):
                with suppress(OSError):
                    _write_private_file(retained_cookie, b"")


@contextmanager
def bilibili_auth_file(settings: Settings, directory: Path) -> Iterator[Path | None]:
    if settings.cookies_from_browser is not None:
        raise ProcessingError("Bilibili authentication requires a prepared browser-cookie session")
    if settings.cookies_file is None:
        yield None
        return
    cookie_path = settings.cookies_file.expanduser().resolve()
    if not cookie_path.is_file() or not 0 < cookie_path.stat().st_size <= _MAX_COOKIE_JAR_BYTES:
        raise ProcessingError("Authorized cookie file is missing, empty, or too large")
    jar = MozillaCookieJar(str(cookie_path))
    with _COOKIE_PARSE_LOCK:
        try:
            with warnings.catch_warnings(record=True):
                warnings.simplefilter("always")
                jar.load(ignore_discard=True, ignore_expires=True)
        except (OSError, UnicodeError):
            jar.clear()
            raise ProcessingError(
                "Authorized cookie file could not be parsed as Netscape cookies"
            ) from None
    credentials: dict[str, str] = {}
    allowed = {"SESSDATA": "sessdata", "bili_jct": "bili_jct"}
    for cookie in jar:
        if cookie.expires not in {None, 0} and cookie.is_expired():
            continue
        domain = cookie.domain.casefold().lstrip(".")
        if domain != "bilibili.com" or cookie.name not in allowed or not cookie.value:
            continue
        field = allowed[cookie.name]
        if field in credentials and credentials[field] != cookie.value:
            raise ProcessingError("Authorized cookie file contains conflicting Bilibili sessions")
        credentials[field] = cookie.value
    if "sessdata" not in credentials:
        raise ProcessingError("Authorized cookie file has no unexpired Bilibili SESSDATA")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(prefix="authentication-", dir=directory) as temporary:
        private_directory = Path(temporary)
        _secure_private_path(private_directory, 0o700)
        auth_path = private_directory / "profiles.toml"
        content = "[profiles.default]\n" + "".join(
            f"{field} = {json.dumps(value)}\n" for field, value in credentials.items()
        )
        _write_private_file(auth_path, content.encode("utf-8"))
        try:
            yield auth_path
        finally:
            if auth_path.exists():
                with suppress(OSError):
                    _write_private_file(auth_path, b"")


def cookie_settings_for_worker(settings: Settings, worker_key: str) -> Settings:
    """Give one concurrent worker an isolated copy of the session cookie jar."""

    session_root = settings._cookie_session_root
    cookie_path = settings.cookies_file
    if session_root is None or cookie_path is None:
        return settings
    worker_directory = session_root / "workers"
    worker_directory.mkdir(mode=0o700, exist_ok=True)
    _secure_private_path(worker_directory, 0o700)
    worker_cookie = worker_directory / f"{stable_hash(worker_key, length=20)}.txt"
    _write_private_file(worker_cookie, cookie_path.read_bytes())
    prepared = settings.model_copy(update={"cookies_file": worker_cookie})
    prepared._authentication_cache_key = settings.authentication_cache_key
    prepared._cookie_session_root = session_root
    return prepared

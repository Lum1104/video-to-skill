from __future__ import annotations

import os
import re
import stat
import tempfile
import warnings
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from http.cookiejar import Cookie, MozillaCookieJar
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
    result = run_command(
        [
            require_program(settings.yt_dlp),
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


class _BilibiliCookies(MozillaCookieJar):
    def __init__(self) -> None:
        super().__init__()
        self.conflicting = False
        self.excluded = False

    def set_cookie(self, cookie: Cookie) -> None:
        # 在 CookieJar 覆盖同名记录之前检查冲突。
        if (
            cookie.domain.casefold().lstrip(".") != "bilibili.com"
            or cookie.name not in {"SESSDATA", "bili_jct"}
            or not cookie.value
            or (cookie.expires != 0 and cookie.is_expired())
        ):
            self.excluded = True
            return
        if not cookie.value.isascii() or re.search(r'[\x00-\x20\x7f";,\\]', cookie.value):
            raise ValueError("Invalid cookie value")
        if any(old.name == cookie.name and old.value != cookie.value for old in self):
            self.conflicting = True
            return
        cookie.domain = ".bilibili.com"
        cookie.domain_specified = True
        cookie.domain_initial_dot = True
        cookie.path = "/"
        cookie.secure = True
        if cookie.expires == 0:
            cookie.expires = None
        super().set_cookie(cookie)


def load_bilibili_cookies(path: Path, *, private: bool = False) -> MozillaCookieJar:
    limit = 1024**2 if private else _MAX_COOKIE_JAR_BYTES
    jar = _BilibiliCookies()
    if not path.is_file() or path.is_symlink():
        raise ProcessingError("Bilibili cookies require a regular file")
    parent = secure_fs.open_directory(path.parent)
    try:
        descriptor = secure_fs.open_file(path.name, os.O_RDONLY, dir_fd=parent)
    finally:
        secure_fs.close_directory(parent)
    with os.fdopen(descriptor, encoding="utf-8") as stream, _COOKIE_PARSE_LOCK:
        metadata = os.fstat(stream.fileno())
        if not stat.S_ISREG(metadata.st_mode) or not 0 < metadata.st_size <= limit:
            raise ProcessingError("Authorized cookie file is empty or exceeds the size limit")
        if private:
            try:
                secure_fs.verify_private_file(stream.fileno())
            except PermissionError:
                raise ProcessingError("Bilibili cookie file must be private") from None
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                # 使用已验证的文件描述符读取 Netscape 格式。
                jar._really_load(stream, str(path), True, True)  # type: ignore[attr-defined]
        except (OSError, UnicodeError):
            raise ProcessingError(
                "Authorized cookie file could not be parsed as Netscape cookies"
            ) from None
    if jar.conflicting:
        raise ProcessingError("Authorized cookie file contains conflicting Bilibili sessions")
    if not any(cookie.name == "SESSDATA" for cookie in jar):
        raise ProcessingError("Authorized cookie file has no unexpired Bilibili SESSDATA")
    if private and jar.excluded:
        raise ProcessingError("Bilibili cookie file contains unrelated or expired cookies")
    return jar


@contextmanager
def bilibili_cookie_file(settings: Settings, directory: Path) -> Iterator[Path | None]:
    if settings.cookies_from_browser is not None:
        raise ProcessingError("Bilibili authentication requires a prepared browser-cookie session")
    if settings.cookies_file is None:
        yield None
        return
    jar = load_bilibili_cookies(settings.cookies_file.expanduser().resolve())
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(prefix="authentication-", dir=directory) as temporary:
        private_directory = Path(temporary)
        _secure_private_path(private_directory, 0o700)
        auth_path = private_directory / "cookies.txt"
        _write_private_file(auth_path, b"")
        try:
            jar.save(str(auth_path), ignore_discard=True)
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

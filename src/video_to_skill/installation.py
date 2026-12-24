"""Install generator and generated skills into supported agent hosts."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import sys
import tempfile
import time
from enum import StrEnum
from importlib.resources import files
from pathlib import Path
from typing import Final

from platformdirs import user_cache_path

from video_to_skill import __version__
from video_to_skill.errors import ProcessingError, VideoToSkillError
from video_to_skill.utils import atomic_write_text, hash_file

_SKILL_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_GENERATOR_NAME: Final = "video-to-skill"
_GENERATOR_POSIX_LAUNCHER: Final = Path("scripts/video-to-skill")
_GENERATOR_WINDOWS_LAUNCHER: Final = Path("scripts/video-to-skill.cmd")
_GENERATOR_RUNTIME: Final = Path("runtime.json")
_GENERATOR_RUNTIME_SCHEMA: Final = 2
# Files written by earlier bundle layouts; removed on update and uninstall.
_GENERATOR_RETIRED_FILES: Final = (Path("scripts/engine.py"),)
SKILL_DIRECTORY_ENV: Final = "VIDEO_TO_SKILL_SKILL_DIR"
_REINSTALL_HINT: Final = (
    "video-to-skill: its Python environment is missing. "
    "Reinstall: run pip install video-to-skill, then video-to-skill install"
)


class SkillHost(StrEnum):
    """Agent hosts with native local Skill discovery."""

    CLAUDE = "claude"
    CODEX = "codex"
    COPILOT = "copilot"
    CURSOR = "cursor"


_PROJECT_SKILL_DIRS: Final[dict[SkillHost, str]] = {
    SkillHost.CLAUDE: ".claude/skills",
    SkillHost.CODEX: ".agents/skills",
    SkillHost.COPILOT: ".github/skills",
    SkillHost.CURSOR: ".cursor/skills",
}

_USER_SKILL_DIRS: Final[dict[SkillHost, str]] = {
    SkillHost.CLAUDE: ".claude/skills",
    SkillHost.CODEX: ".agents/skills",
    SkillHost.COPILOT: ".copilot/skills",
    SkillHost.CURSOR: ".cursor/skills",
}


_HOME_MARKERS: Final[dict[SkillHost, tuple[str, ...]]] = {
    SkillHost.CLAUDE: (".claude",),
    SkillHost.CODEX: (".codex", ".agents"),
    SkillHost.COPILOT: (".copilot",),
    SkillHost.CURSOR: (".cursor",),
}


def detect_hosts(user_home: Path | None = None) -> list[SkillHost]:
    """Return the hosts whose user configuration directory exists on this machine."""

    base = (user_home or Path.home()).expanduser()
    return [
        host
        for host in SkillHost
        if any((base / marker).is_dir() for marker in _HOME_MARKERS[host])
    ]


def host_invocation_prefix(host: SkillHost) -> str:
    """Return the slash/dollar invocation prefix for a supported host."""

    return "$" if host == SkillHost.CODEX else "/"


def host_skill_root(
    host: SkillHost,
    *,
    project: bool = False,
    project_root: Path | None = None,
    user_home: Path | None = None,
) -> Path:
    """Return the documented native Skill root for a host and scope."""

    if project:
        base = (project_root or Path.cwd()).expanduser().resolve()
        return base / _PROJECT_SKILL_DIRS[host]
    base = (user_home or Path.home()).expanduser().resolve()
    return base / _USER_SKILL_DIRS[host]


def _skill_name(skill_directory: Path) -> str:
    skill_path = skill_directory / "SKILL.md"
    if not skill_path.is_file():
        raise ProcessingError(f"Generated skill has no SKILL.md: {skill_directory}")
    text = skill_path.read_text(encoding="utf-8", errors="replace")
    if not text.startswith("---\n"):
        raise ProcessingError(f"Generated skill has no YAML frontmatter: {skill_path}")
    end = text.find("\n---", 4)
    if end < 0:
        raise ProcessingError(f"Generated skill has unterminated YAML frontmatter: {skill_path}")
    name = ""
    for line in text[4:end].splitlines():
        key, separator, value = line.partition(":")
        if separator and key.strip() == "name":
            name = value.strip().strip("\"'")
            break
    if not _SKILL_NAME_RE.fullmatch(name) or len(name) > 64:
        raise ProcessingError(
            "Generated skill frontmatter name must use lowercase letters, digits, and "
            "hyphens and be at most 64 characters"
        )
    return name


def _tree_manifest(root: Path) -> dict[str, str]:
    manifest: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ProcessingError(f"Skill packages cannot contain symbolic links: {path}")
        if path.is_file():
            manifest[path.relative_to(root).as_posix()] = hash_file(path)
    return manifest


def install_generated_skill(
    skill_directory: Path,
    skill_root: Path,
    *,
    overwrite: bool = False,
) -> tuple[Path, str]:
    """Atomically install (or with overwrite=True, safely update) a generated Skill."""

    source = skill_directory.expanduser().resolve()
    if not source.is_dir():
        raise ProcessingError(f"Generated skill directory does not exist: {source}")
    name = _skill_name(source)
    source_manifest = _tree_manifest(source)
    if not source_manifest:
        raise ProcessingError(f"Generated skill directory is empty: {source}")

    root = skill_root.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    target = root / name
    if target.is_symlink():
        raise ProcessingError(f"Refusing to replace symbolic-link target: {target}")
    updating = False
    if target.exists():
        if not target.is_dir():
            raise ProcessingError(f"Skill installation target is not a directory: {target}")
        if _tree_manifest(target) == source_manifest:
            return target, "unchanged"
        if not overwrite:
            raise ProcessingError(
                f"A different skill named '{name}' already exists at {target}. "
                "Keep the generated artifact and choose a different name or re-run with "
                "--force to replace the existing skill."
            )
        updating = True

    staging_root = Path(tempfile.mkdtemp(prefix=f".{name}.", dir=root))
    staged = staging_root / name
    backup = staging_root / f"{name}.backup"
    preserve_staging = False
    try:
        shutil.copytree(source, staged)
        if updating:
            os.replace(target, backup)
            try:
                os.replace(staged, target)
            except OSError as install_exc:
                try:
                    os.replace(backup, target)
                except OSError as rollback_exc:
                    preserve_staging = True
                    raise ProcessingError(
                        f"Could not install generated skill at {target}: {install_exc}. "
                        f"Rollback also failed ({rollback_exc}); original skill backup preserved at {backup}."
                    ) from install_exc
                raise
        else:
            os.replace(staged, target)
    except OSError as exc:
        raise ProcessingError(f"Could not install generated skill at {target}: {exc}") from exc
    finally:
        if not preserve_staging:
            shutil.rmtree(staging_root, ignore_errors=True)
    return target, ("updated" if updating else "installed")


def bundled_skill_text() -> str:
    packaged = files("video_to_skill").joinpath("bundled", "SKILL.md")
    if packaged.is_file():
        return packaged.read_text(encoding="utf-8")
    raise ProcessingError("The bundled video-to-skill SKILL.md could not be located")


def bundled_reference_files() -> dict[Path, str]:
    """Return on-demand reference Markdown files shipped alongside SKILL.md."""

    result: dict[Path, str] = {}
    packaged_dir = files("video_to_skill").joinpath("bundled", "references")
    if packaged_dir.is_dir():
        for entry in sorted(packaged_dir.iterdir(), key=lambda item: item.name):
            if entry.is_file() and entry.name.endswith(".md"):
                result[Path("references") / entry.name] = entry.read_text(encoding="utf-8")
    return result


def _bound_python_executable() -> Path:
    if not sys.executable:
        raise ProcessingError("Cannot install the generator bundle without a Python executable")
    executable = Path(os.path.abspath(Path(sys.executable).expanduser()))
    if not executable.is_file():
        raise ProcessingError(f"Generator Python executable is not a file: {executable}")
    return executable


def _posix_launcher(python_executable: Path) -> str:
    return (
        "#!/bin/sh\n"
        "set -eu\n\n"
        'script_dir=$(CDPATH= cd "$(dirname "$0")" && pwd)\n'
        f"python_executable={shlex.quote(str(python_executable))}\n"
        'if [ ! -x "$python_executable" ]; then\n'
        f"  echo {shlex.quote(_REINSTALL_HINT)} >&2\n"
        "  exit 127\n"
        "fi\n"
        f'{SKILL_DIRECTORY_ENV}=$(dirname "$script_dir")\n'
        f"export {SKILL_DIRECTORY_ENV}\n"
        'exec "$python_executable" -P -m video_to_skill "$@"\n'
    )


def _windows_launcher(python_executable: Path) -> str:
    executable = str(python_executable)
    if '"' in executable:
        raise ProcessingError("Generator Python path cannot contain a double quote")
    executable = executable.replace("%", "%%")
    return (
        "@echo off\n"
        "setlocal\n"
        f'set "V2S_PYTHON={executable}"\n'
        'if not exist "%V2S_PYTHON%" goto missing\n'
        f'set "{SKILL_DIRECTORY_ENV}=%~dp0.."\n'
        '"%V2S_PYTHON%" -P -m video_to_skill %*\n'
        "exit /b %errorlevel%\n"
        ":missing\n"
        f"echo {_REINSTALL_HINT} 1>&2\n"
        "exit /b 127\n"
    )


def _generator_bundle_files() -> dict[Path, str]:
    python_executable = _bound_python_executable()
    runtime = {
        "schema_version": _GENERATOR_RUNTIME_SCHEMA,
        "engine": "video_to_skill",
        "engine_version": __version__,
        "python_executable": str(python_executable),
        "launchers": {
            "posix": _GENERATOR_POSIX_LAUNCHER.as_posix(),
            "windows": _GENERATOR_WINDOWS_LAUNCHER.as_posix(),
        },
    }
    return {
        Path("SKILL.md"): bundled_skill_text(),
        **bundled_reference_files(),
        _GENERATOR_POSIX_LAUNCHER: _posix_launcher(python_executable),
        _GENERATOR_WINDOWS_LAUNCHER: _windows_launcher(python_executable),
        _GENERATOR_RUNTIME: json.dumps(
            runtime,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
    }


def _read_generator_record(directory: Path) -> dict[str, object] | None:
    """Return runtime.json when the directory is a bundle this engine manages."""

    record_path = directory / _GENERATOR_RUNTIME
    if directory.is_symlink() or record_path.is_symlink() or not record_path.is_file():
        return None
    try:
        payload = json.loads(record_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or payload.get("engine") != "video_to_skill":
        return None
    return payload


def _stale_managed_files(root: Path, contents: dict[Path, str]) -> list[Path]:
    stale = [root / relative for relative in _GENERATOR_RETIRED_FILES]
    references = root / "references"
    if references.is_dir() and not references.is_symlink():
        stale.extend(
            path for path in references.glob("*.md") if path.relative_to(root) not in contents
        )
    return [path for path in stale if path.is_file() and not path.is_symlink()]


def _write_generator_bundle(root: Path, contents: dict[Path, str]) -> None:
    for relative, content in contents.items():
        target = root / relative
        # A running Windows launcher must not be replaced; unchanged files are left alone.
        if target.is_file() and not target.is_symlink():
            try:
                if target.read_text(encoding="utf-8") == content:
                    continue
            except (OSError, UnicodeError):
                pass
        atomic_write_text(target, content)
        if relative == _GENERATOR_POSIX_LAUNCHER:
            target.chmod(0o755)
    for path in _stale_managed_files(root, contents):
        path.unlink()


def _generator_bundle_matches(root: Path, contents: dict[Path, str]) -> bool:
    for relative, content in contents.items():
        target = root / relative
        if target.is_symlink() or not target.is_file():
            return False
        try:
            if target.read_text(encoding="utf-8") != content:
                return False
        except OSError:
            return False
    if _stale_managed_files(root, contents):
        return False
    posix_launcher = root / _GENERATOR_POSIX_LAUNCHER
    return os.name == "nt" or os.access(posix_launcher, os.X_OK)


def legacy_backup_root() -> Path:
    """Directory that receives source-form generator copies replaced by `install --force`."""

    return user_cache_path("video-to-skill") / "legacy-skills"


def _is_legacy_source_checkout(directory: Path) -> bool:
    return (directory / "pyproject.toml").is_file() and (
        directory / "src" / "video_to_skill"
    ).is_dir()


def _retire_legacy_checkout(directory: Path) -> None:
    backups = legacy_backup_root()
    backups.mkdir(parents=True, exist_ok=True)
    destination = backups / f"{_GENERATOR_NAME}-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
    shutil.move(str(directory), str(destination))


def install_generator_skill(skill_root: Path, *, overwrite: bool = False) -> tuple[Path, str]:
    """Install the generator bundle bound to this Python without clobbering conflicts.

    Returns the installed SKILL.md and one of `installed`, `unchanged`, `updated`, or
    `migrated` (a source-form copy or link from an earlier release was replaced).
    """

    root = skill_root.expanduser().resolve()
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ProcessingError(f"Could not create generator Skill root {root}: {exc}") from exc
    target_directory = root / _GENERATOR_NAME
    skill_path = target_directory / "SKILL.md"
    contents = _generator_bundle_files()
    migrated = False

    try:
        if target_directory.is_symlink():
            if not overwrite:
                raise ProcessingError(
                    f"{target_directory} is a symbolic link left by another installer. "
                    "Re-run with --force to remove the link and install the packaged Skill."
                )
            target_directory.unlink()
            migrated = True
        elif target_directory.is_dir() and _is_legacy_source_checkout(target_directory):
            if not overwrite:
                raise ProcessingError(
                    f"{target_directory} is a source-form copy from an earlier release. "
                    f"Re-run with --force to replace it; the copy is moved to "
                    f"{legacy_backup_root()}."
                )
            _retire_legacy_checkout(target_directory)
            migrated = True
    except OSError as exc:
        raise ProcessingError(
            f"Could not replace the earlier installation at {target_directory}: {exc}"
        ) from exc

    if target_directory.exists():
        if not target_directory.is_dir():
            raise ProcessingError(
                f"Generator installation target is not a directory: {target_directory}"
            )
        _tree_manifest(target_directory)
        if _generator_bundle_matches(target_directory, contents):
            return skill_path, "unchanged"
        if not overwrite:
            raise ProcessingError(
                f"A different generator skill or runtime bundle already exists at "
                f"{target_directory}. Use --force to update the managed bundle files."
            )
        try:
            _write_generator_bundle(target_directory, contents)
        except OSError as exc:
            raise ProcessingError(
                f"Could not update generator bundle at {target_directory}: {exc}"
            ) from exc
        return skill_path, "updated"

    staging_root = Path(tempfile.mkdtemp(prefix=f".{_GENERATOR_NAME}.", dir=root))
    staged = staging_root / _GENERATOR_NAME
    try:
        staged.mkdir()
        _write_generator_bundle(staged, contents)
        os.replace(staged, target_directory)
    except OSError as exc:
        raise ProcessingError(
            f"Could not install generator bundle at {target_directory}: {exc}"
        ) from exc
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)
    return skill_path, ("migrated" if migrated else "installed")


def refresh_generator_skill(directory: Path) -> bool:
    """Rewrite an installed bundle whose recorded engine version differs from this one.

    Only bundles this engine manages are touched, and only after an upgrade or downgrade:
    a bundle recorded for the current version is left alone even if its files were edited.
    """

    try:
        target = directory.expanduser().resolve()
        if target.name != _GENERATOR_NAME:
            return False
        record = _read_generator_record(target)
        if record is None or record.get("engine_version") == __version__:
            return False
        _write_generator_bundle(target, _generator_bundle_files())
    except (OSError, VideoToSkillError):
        return False
    return True


def uninstall_generator_skill(skill_root: Path) -> tuple[Path, str]:
    """Remove the managed generator bundle files beneath a Skill root.

    Returns the bundle directory and `absent`, `skipped` (not managed by this engine),
    `removed`, or `partial` (managed files removed, other files kept).
    """

    target = skill_root.expanduser().resolve() / _GENERATOR_NAME
    if not target.exists() and not target.is_symlink():
        return target, "absent"
    if _read_generator_record(target) is None:
        return target, "skipped"
    managed = [
        target / relative for relative in (*_generator_bundle_files(), *_GENERATOR_RETIRED_FILES)
    ]
    try:
        for path in managed:
            if path.is_file() and not path.is_symlink():
                path.unlink()
        for directory in (target / "scripts", target / "references", target):
            if directory.is_dir() and not directory.is_symlink() and not any(directory.iterdir()):
                directory.rmdir()
    except OSError as exc:
        raise ProcessingError(f"Could not remove generator bundle at {target}: {exc}") from exc
    return target, ("partial" if target.exists() else "removed")

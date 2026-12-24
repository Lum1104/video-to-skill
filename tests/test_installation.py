import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from video_to_skill import __version__, installation
from video_to_skill.errors import ProcessingError
from video_to_skill.installation import (
    SkillHost,
    detect_hosts,
    host_skill_root,
    install_generated_skill,
    install_generator_skill,
    refresh_generator_skill,
    uninstall_generator_skill,
)


def _write_generated_skill(root: Path, *, name: str = "course-skill") -> Path:
    root.mkdir()
    (root / "SKILL.md").write_text(
        f"""---
name: {name}
description: Teach and apply the grounded course.
---

# Course
""",
        encoding="utf-8",
    )
    (root / "sources.md").write_text("# Sources\n", encoding="utf-8")
    return root


def _launcher_command(bundle: Path, *arguments: str) -> list[str]:
    if os.name == "nt":
        launcher = bundle / "scripts/video-to-skill.cmd"
        return [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", str(launcher), *arguments]
    return [str(bundle / "scripts/video-to-skill"), *arguments]


def test_install_generator_skill_is_idempotent(tmp_path: Path) -> None:
    path, status = install_generator_skill(tmp_path)
    assert status == "installed"
    assert "name: video-to-skill" in path.read_text(encoding="utf-8")
    bundle = path.parent
    posix_launcher = bundle / "scripts/video-to-skill"
    runtime = json.loads((bundle / "runtime.json").read_text(encoding="utf-8"))
    assert sorted(item.name for item in (bundle / "scripts").iterdir()) == [
        "video-to-skill",
        "video-to-skill.cmd",
    ]
    assert (bundle / "references/worker-protocol.md").is_file()
    if os.name != "nt":
        assert posix_launcher.stat().st_mode & stat.S_IXUSR
    assert runtime["python_executable"] == str(Path(sys.executable).absolute())
    assert runtime["engine_version"] == __version__

    result = subprocess.run(
        _launcher_command(bundle, "--version"),
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip()

    assert install_generator_skill(tmp_path) == (path, "unchanged")


def test_launcher_reports_a_missing_python_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        installation, "_bound_python_executable", lambda: tmp_path / "gone" / "python"
    )
    path, _ = install_generator_skill(tmp_path / "skills")

    result = subprocess.run(
        _launcher_command(path.parent, "--version"),
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 127
    assert "pip install video-to-skill" in result.stderr


def test_install_refuses_different_existing_skill_without_force(tmp_path: Path) -> None:
    target = tmp_path / "video-to-skill" / "SKILL.md"
    target.parent.mkdir()
    target.write_text("different", encoding="utf-8")
    notes = target.parent / "user-notes.md"
    notes.write_text("preserve", encoding="utf-8")
    with pytest.raises(Exception, match="different generator skill"):
        install_generator_skill(tmp_path)
    assert target.read_text(encoding="utf-8") == "different"
    assert not (target.parent / "scripts/video-to-skill").exists()

    path, status = install_generator_skill(tmp_path, overwrite=True)
    assert path == target
    assert status == "updated"
    assert "name: video-to-skill" in target.read_text(encoding="utf-8")
    assert (target.parent / "scripts/video-to-skill").is_file()
    assert notes.read_text(encoding="utf-8") == "preserve"


def test_install_generator_refuses_to_overwrite_tampered_runtime(tmp_path: Path) -> None:
    path, _ = install_generator_skill(tmp_path)
    launcher = path.parent / "scripts/video-to-skill"
    launcher.write_text("#!/bin/sh\nexit 42\n", encoding="utf-8")

    with pytest.raises(ProcessingError, match="different generator skill"):
        install_generator_skill(tmp_path)
    assert launcher.read_text(encoding="utf-8") == "#!/bin/sh\nexit 42\n"


def test_upgrade_refreshes_the_bundle_but_same_version_edits_are_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(installation, "__version__", "0.0.1")
    path, _ = install_generator_skill(tmp_path)
    bundle = path.parent
    (bundle / "scripts/engine.py").write_text("retired", encoding="utf-8")
    (bundle / "references/retired.md").write_text("retired", encoding="utf-8")
    path.write_text("edited by the user", encoding="utf-8")

    assert not refresh_generator_skill(bundle)
    assert path.read_text(encoding="utf-8") == "edited by the user"

    monkeypatch.setattr(installation, "__version__", "0.0.2")
    assert refresh_generator_skill(bundle)
    assert "name: video-to-skill" in path.read_text(encoding="utf-8")
    assert json.loads((bundle / "runtime.json").read_text())["engine_version"] == "0.0.2"
    assert not (bundle / "scripts/engine.py").exists()
    assert not (bundle / "references/retired.md").exists()
    assert not refresh_generator_skill(bundle)


def test_refresh_ignores_directories_it_does_not_manage(tmp_path: Path) -> None:
    foreign = tmp_path / "video-to-skill"
    foreign.mkdir()
    (foreign / "SKILL.md").write_text("someone else's", encoding="utf-8")

    assert not refresh_generator_skill(foreign)
    assert not refresh_generator_skill(tmp_path / "missing")
    assert (foreign / "SKILL.md").read_text(encoding="utf-8") == "someone else's"


def test_legacy_source_checkout_is_replaced_only_with_force(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backups = tmp_path / "backups"
    monkeypatch.setattr(installation, "legacy_backup_root", lambda: backups)
    legacy = tmp_path / "skills" / "video-to-skill"
    (legacy / "src" / "video_to_skill").mkdir(parents=True)
    (legacy / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    (legacy / "SKILL.md").write_text("old", encoding="utf-8")

    with pytest.raises(ProcessingError, match="source-form copy"):
        install_generator_skill(tmp_path / "skills")
    assert (legacy / "SKILL.md").read_text(encoding="utf-8") == "old"

    path, status = install_generator_skill(tmp_path / "skills", overwrite=True)
    assert status == "migrated"
    assert not (legacy / "pyproject.toml").exists()
    assert "name: video-to-skill" in path.read_text(encoding="utf-8")
    [moved] = list(backups.iterdir())
    assert (moved / "SKILL.md").read_text(encoding="utf-8") == "old"


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need privileges on Windows")
def test_symlinked_installation_is_unlinked_only_with_force(tmp_path: Path) -> None:
    elsewhere = tmp_path / "canonical"
    elsewhere.mkdir()
    (elsewhere / "SKILL.md").write_text("linked", encoding="utf-8")
    root = tmp_path / "skills"
    root.mkdir()
    (root / "video-to-skill").symlink_to(elsewhere, target_is_directory=True)

    with pytest.raises(ProcessingError, match="symbolic link"):
        install_generator_skill(root)

    path, status = install_generator_skill(root, overwrite=True)
    assert status == "migrated"
    assert not path.parent.is_symlink()
    assert (elsewhere / "SKILL.md").read_text(encoding="utf-8") == "linked"
    assert sorted(item.name for item in elsewhere.iterdir()) == ["SKILL.md"]


def test_uninstall_removes_managed_files_and_keeps_user_files(tmp_path: Path) -> None:
    assert uninstall_generator_skill(tmp_path)[1] == "absent"

    path, _ = install_generator_skill(tmp_path)
    assert uninstall_generator_skill(tmp_path) == (path.parent, "removed")
    assert not path.parent.exists()

    path, _ = install_generator_skill(tmp_path)
    notes = path.parent / "references" / "my-notes.txt"
    notes.write_text("mine", encoding="utf-8")
    assert uninstall_generator_skill(tmp_path)[1] == "partial"
    assert notes.read_text(encoding="utf-8") == "mine"
    assert not path.exists()
    assert not (path.parent / "scripts").exists()


def test_uninstall_skips_a_skill_it_did_not_install(tmp_path: Path) -> None:
    foreign = tmp_path / "video-to-skill"
    foreign.mkdir()
    (foreign / "SKILL.md").write_text("someone else's", encoding="utf-8")

    assert uninstall_generator_skill(tmp_path) == (foreign, "skipped")
    assert (foreign / "SKILL.md").is_file()


def test_detect_hosts_reads_user_configuration_directories(tmp_path: Path) -> None:
    assert detect_hosts(tmp_path) == []
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".agents").mkdir()
    (tmp_path / ".cursor").write_text("a file is not a host directory", encoding="utf-8")
    assert detect_hosts(tmp_path) == [SkillHost.CLAUDE, SkillHost.CODEX]


def test_host_skill_roots_follow_native_conventions(tmp_path: Path) -> None:
    project = tmp_path / "project"
    user_home = tmp_path / "user"
    assert (
        host_skill_root(
            SkillHost.CLAUDE,
            project=True,
            project_root=project,
        )
        == project.resolve() / ".claude/skills"
    )
    assert (
        host_skill_root(
            SkillHost.CODEX,
            project=True,
            project_root=project,
        )
        == project.resolve() / ".agents/skills"
    )
    assert (
        host_skill_root(
            SkillHost.CLAUDE,
            user_home=user_home,
        )
        == user_home.resolve() / ".claude/skills"
    )
    assert (
        host_skill_root(
            SkillHost.CODEX,
            user_home=user_home,
        )
        == user_home.resolve() / ".agents/skills"
    )


def test_install_generated_skill_uses_frontmatter_name_and_is_idempotent(
    tmp_path: Path,
) -> None:
    source = _write_generated_skill(tmp_path / "staged-output", name="grounded-course")
    skill_root = tmp_path / "skills"
    target, status = install_generated_skill(source, skill_root)
    assert status == "installed"
    assert target == skill_root.resolve() / "grounded-course"
    assert (target / "sources.md").is_file()

    repeated_target, repeated_status = install_generated_skill(source, skill_root)
    assert repeated_target == target
    assert repeated_status == "unchanged"


def test_install_generated_skill_preserves_conflicting_existing_skill(tmp_path: Path) -> None:
    source = _write_generated_skill(tmp_path / "generated")
    skill_root = tmp_path / "skills"
    target = skill_root / "course-skill"
    target.mkdir(parents=True)
    existing = target / "SKILL.md"
    existing.write_text("user-owned", encoding="utf-8")

    with pytest.raises(ProcessingError, match="different skill"):
        install_generated_skill(source, skill_root)
    assert existing.read_text(encoding="utf-8") == "user-owned"


def test_install_generated_skill_rejects_symlinks(tmp_path: Path) -> None:
    source = _write_generated_skill(tmp_path / "generated")
    outside = tmp_path / "outside.md"
    outside.write_text("outside", encoding="utf-8")
    (source / "linked.md").symlink_to(outside)

    with pytest.raises(ProcessingError, match="symbolic links"):
        install_generated_skill(source, tmp_path / "skills")


def test_install_generated_skill_overwrite_replaces_existing_safely(tmp_path: Path) -> None:
    source = _write_generated_skill(tmp_path / "generated-v2")
    skill_root = tmp_path / "skills"
    target = skill_root / "course-skill"
    target.mkdir(parents=True)
    (target / "SKILL.md").write_text("old-version", encoding="utf-8")
    (target / "stale.md").write_text("stale", encoding="utf-8")

    installed, status = install_generated_skill(source, skill_root, overwrite=True)
    assert installed == target.resolve()
    assert status == "updated"
    assert "course-skill" in (installed / "SKILL.md").read_text(encoding="utf-8")
    assert not (installed / "stale.md").exists()


def test_additional_host_skill_roots_and_prefixes(tmp_path: Path) -> None:
    from video_to_skill.installation import host_invocation_prefix

    project_root = tmp_path / "repo"
    user_home = tmp_path / "home"
    assert (
        host_skill_root(SkillHost.COPILOT, project=True, project_root=project_root)
        == project_root.resolve() / ".github/skills"
    )
    assert (
        host_skill_root(SkillHost.COPILOT, user_home=user_home)
        == user_home.resolve() / ".copilot/skills"
    )
    assert (
        host_skill_root(SkillHost.CURSOR, project=True, project_root=project_root)
        == project_root.resolve() / ".cursor/skills"
    )
    assert (
        host_skill_root(SkillHost.CURSOR, user_home=user_home)
        == user_home.resolve() / ".cursor/skills"
    )
    assert host_invocation_prefix(SkillHost.CLAUDE) == "/"
    assert host_invocation_prefix(SkillHost.CODEX) == "$"
    assert host_invocation_prefix(SkillHost.COPILOT) == "/"
    assert host_invocation_prefix(SkillHost.CURSOR) == "/"

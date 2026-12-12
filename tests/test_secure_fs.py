from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from windows_acl import (
    assert_everyone_can_read,
    assert_private_windows_file,
    grant_everyone_access,
)

from video_to_skill import secure_fs
from video_to_skill.config import Settings
from video_to_skill.errors import ProcessingError
from video_to_skill.workspace import Workspace


@pytest.mark.parametrize("scoped", [False, True])
def test_workspace_file_lifecycle(tmp_path: Path, scoped: bool) -> None:
    workspace = Workspace.create(root=tmp_path / "workspace", inputs=[], settings=Settings())
    if scoped:
        workspace = workspace.for_skill("portable-skill")
    path = workspace.analysis_dir / "nested" / "state.json"
    workspace.write_file_bytes(path, b'{"state":"initial"}\r\n\x1a')
    assert workspace.read_file_bytes(path) == b'{"state":"initial"}\r\n\x1a'
    with pytest.raises(ProcessingError, match="already exists"):
        workspace.write_file_bytes(path, b"replacement", overwrite=False)
    workspace.write_file_bytes(path, b"updated")
    assert workspace.read_file_bytes(path) == b"updated"
    with pytest.raises(ProcessingError, match="size limit"):
        workspace.read_file_bytes(path, max_bytes=1)
    workspace.remove_file(path)
    assert not path.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows directory junctions")
@pytest.mark.parametrize("scoped", [False, True])
def test_windows_workspace_rejects_junctions(tmp_path: Path, scoped: bool) -> None:
    workspace = Workspace.create(root=tmp_path / "workspace", inputs=[], settings=Settings())
    if scoped:
        workspace = workspace.for_skill("portable-skill")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret").write_bytes(b"unchanged")
    junction = workspace.analysis_dir / "junction"
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junction), str(outside)],
        check=True,
        capture_output=True,
    )
    for operation in (
        lambda: workspace.ensure_directory(junction / "created"),
        lambda: workspace.read_file_bytes(junction / "secret"),
        lambda: workspace.write_file_bytes(junction / "secret", b"changed"),
        lambda: workspace.remove_file(junction / "secret"),
    ):
        with pytest.raises(ProcessingError, match="unsafe"):
            operation()
    assert (outside / "secret").read_bytes() == b"unchanged"
    assert not (outside / "created").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows directory handle sharing")
def test_windows_open_directory_blocks_parent_replacement(tmp_path: Path) -> None:
    directory = tmp_path / "pinned"
    directory.mkdir()
    handle = secure_fs.open_directory(directory)
    try:
        with pytest.raises(PermissionError):
            directory.rename(tmp_path / "moved")
    finally:
        secure_fs.close_directory(handle)
    directory.rename(tmp_path / "moved")


@pytest.mark.skipif(os.name != "nt", reason="Windows alternate data streams")
def test_windows_workspace_rejects_alternate_data_streams(tmp_path: Path) -> None:
    workspace = Workspace.create(root=tmp_path / "workspace", inputs=[], settings=Settings())
    path = workspace.analysis_dir / "state"
    workspace.write_file_bytes(path, b"unchanged")
    with pytest.raises(ProcessingError, match="unsafe"):
        workspace.write_file_bytes(path.with_name("state:hidden"), b"hidden")
    assert path.read_bytes() == b"unchanged"


@pytest.mark.skipif(os.name != "nt", reason="Windows native access control")
@pytest.mark.parametrize("mode", [0o600, 0o400])
def test_windows_file_is_private_before_writing(tmp_path: Path, mode: int) -> None:
    directory = tmp_path / "shared"
    directory.mkdir()
    grant_everyone_access(directory, inherit=True)
    inherited = directory / "inherited"
    inherited.write_bytes(b"public")
    assert_everyone_can_read(inherited)
    parent = secure_fs.open_directory(directory)
    path = directory / "private"
    flags = os.O_RDWR if mode & 0o200 else os.O_RDONLY
    try:
        descriptor = secure_fs.open_file(
            path.name, flags | os.O_CREAT | os.O_EXCL, mode, dir_fd=parent
        )
        try:
            assert_private_windows_file(path, writable=bool(mode & 0o200))
            if mode & 0o200:
                os.write(descriptor, b"private evidence")
                assert path.read_bytes() == b"private evidence"
            else:
                with pytest.raises(PermissionError):
                    path.write_bytes(b"must be denied")
        finally:
            os.close(descriptor)
        secure_fs.chmod(path.name, 0o600, dir_fd=parent)
        assert_private_windows_file(path)
    finally:
        secure_fs.close_directory(parent)

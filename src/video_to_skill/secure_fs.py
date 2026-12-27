from __future__ import annotations

import errno
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast


@dataclass(frozen=True)
class WindowsDirectory:
    path: Path
    handle: int


Directory = int | WindowsDirectory


def _windows_api() -> Any:
    if sys.platform != "win32":
        raise NotImplementedError("Windows handles require Windows")
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.GetFileInformationByHandleEx.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    kernel.GetFileInformationByHandleEx.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    return kernel


def _windows_private_descriptor(mode: int) -> Any:
    if sys.platform != "win32":
        raise NotImplementedError("Windows permissions require Windows")
    import ntsecuritycon
    import win32api
    import win32con
    import win32security

    if mode & ~0o700:
        raise ValueError("Windows secure files require owner-only permissions")
    token: Any = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        owner = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
    finally:
        token.Close()
    permissions = (
        win32con.DELETE
        | win32con.READ_CONTROL
        | win32con.WRITE_DAC
        | win32con.WRITE_OWNER
        | ntsecuritycon.FILE_WRITE_ATTRIBUTES
    )
    for bit, rights in (
        (0o400, ntsecuritycon.FILE_GENERIC_READ),
        (0o200, ntsecuritycon.FILE_GENERIC_WRITE),
        (0o100, ntsecuritycon.FILE_GENERIC_EXECUTE),
    ):
        if mode & bit:
            permissions |= rights
    acl = win32security.ACL()
    acl.AddAccessAllowedAce(win32security.ACL_REVISION, permissions, owner)
    descriptor = win32security.SECURITY_DESCRIPTOR()
    descriptor.SetSecurityDescriptorOwner(owner, False)
    descriptor.SetSecurityDescriptorDacl(True, acl, False)
    descriptor.SetSecurityDescriptorControl(
        win32security.SE_DACL_PROTECTED, win32security.SE_DACL_PROTECTED
    )
    return descriptor


def _verify_windows_permissions(handle: int, expected: Any) -> None:
    if sys.platform != "win32":
        raise NotImplementedError("Windows permissions require Windows")
    import win32security

    actual = win32security.GetSecurityInfo(
        handle,
        win32security.SE_FILE_OBJECT,
        win32security.OWNER_SECURITY_INFORMATION | win32security.DACL_SECURITY_INFORMATION,
    )
    acl = actual.GetSecurityDescriptorDacl()
    if (
        not actual.GetSecurityDescriptorControl()[0] & win32security.SE_DACL_PROTECTED
        or actual.GetSecurityDescriptorOwner() != expected.GetSecurityDescriptorOwner()
        or acl is None
        or acl.GetAceCount() != 1
        or acl.GetAce(0) != expected.GetSecurityDescriptorDacl().GetAce(0)
    ):
        raise OSError(errno.EACCES, "Filesystem did not enforce owner-only Windows permissions")


def verify_private_file(descriptor: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        handle = msvcrt.get_osfhandle(descriptor)
        _verify_windows_permissions(handle, _windows_private_descriptor(0o600))
    elif os.fstat(descriptor).st_mode & 0o077:
        raise PermissionError(errno.EACCES, "File must have owner-only permissions")


def _windows_open(
    path: Path, *, access: int, creation: int, directory: bool, mode: int | None = None
) -> int:
    if sys.platform != "win32":
        raise NotImplementedError("Windows handles require Windows")
    import ctypes
    from ctypes import wintypes

    kernel = _windows_api()
    # OPEN_REPARSE_POINT 禁止跟随链接。目录不共享 DELETE 以保持父目录链稳定。
    flags = 0x00200000 | 0x02000000
    sharing = 0x1 | 0x2 | (0 if directory else 0x4)
    security = None
    descriptor = None
    if mode is not None:

        class SecurityAttributes(ctypes.Structure):
            _fields_ = [
                ("length", wintypes.DWORD),
                ("descriptor", ctypes.c_void_p),
                ("inherit", wintypes.BOOL),
            ]

        # 创建时设置受保护的 DACL。保证写入内容前已经禁止权限继承。
        descriptor = _windows_private_descriptor(mode)
        descriptor_bytes = ctypes.create_string_buffer(bytes(descriptor))
        security = SecurityAttributes(
            ctypes.sizeof(SecurityAttributes),
            ctypes.cast(descriptor_bytes, ctypes.c_void_p),
            False,
        )
        if not mode & 0o200:
            flags |= 0x1
    handle = kernel.CreateFileW(
        str(path),
        access,
        sharing,
        ctypes.byref(security) if security is not None else None,
        creation,
        flags,
        None,
    )
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    transferred = False
    try:
        # FileAttributeTagInfo 包含文件及目录的属性和 reparse tag。
        attributes = (wintypes.DWORD * 2)()
        if not kernel.GetFileInformationByHandleEx(
            handle, 9, attributes, ctypes.sizeof(attributes)
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        if attributes[0] & 0x400:
            raise OSError(errno.ELOOP, "Reparse points are not allowed", str(path))
        if bool(attributes[0] & 0x10) != directory:
            raise OSError(
                errno.ENOTDIR if directory else errno.EISDIR, "Unexpected file type", str(path)
            )
        if descriptor is not None:
            _verify_windows_permissions(handle, descriptor)
        transferred = True
        return int(handle)
    finally:
        if not transferred:
            kernel.CloseHandle(handle)


def _child(directory: WindowsDirectory, name: str | Path) -> Path:
    if sys.platform != "win32":
        raise NotImplementedError("Windows handles require Windows")
    component = str(name)
    if sys.version_info >= (3, 13):
        reserved = os.path.isreserved(component)
    else:
        reserved = Path(component).is_reserved()
    if (
        component in {"", ".", ".."}
        or any(character in component for character in "/\\:")
        or component.endswith((".", " "))
        or reserved
    ):
        raise OSError(errno.EINVAL, "Invalid directory child", component)
    return directory.path / component


def open_directory(path: str | Path, *, dir_fd: Directory | None = None) -> Directory:
    if sys.platform != "win32":
        assert dir_fd is None or isinstance(dir_fd, int)
        return os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
    assert dir_fd is None or isinstance(dir_fd, WindowsDirectory)
    absolute = _child(dir_fd, path) if dir_fd is not None else Path(os.path.abspath(path))
    return WindowsDirectory(
        absolute,
        _windows_open(absolute, access=0x80000000, creation=3, directory=True),
    )


def close_directory(directory: Directory) -> None:
    if isinstance(directory, int):
        os.close(directory)
    else:
        if sys.platform != "win32":
            raise NotImplementedError("Windows handles require Windows")
        import ctypes

        if not _windows_api().CloseHandle(directory.handle):
            raise ctypes.WinError(ctypes.get_last_error())


def sync_directory(directory: Directory) -> None:
    if isinstance(directory, int):
        os.fsync(directory)


def open_file(path: str | Path, flags: int, mode: int = 0o600, *, dir_fd: Directory) -> int:
    if isinstance(dir_fd, int):
        if sys.platform == "win32":
            raise ValueError("Windows operations require a native directory handle")
        return os.open(path, flags | os.O_NOFOLLOW, mode, dir_fd=dir_fd)
    if sys.platform != "win32":
        raise NotImplementedError("Windows handles require Windows")
    import msvcrt

    access = (
        0xC0000000 if flags & os.O_RDWR else (0x40000000 if flags & os.O_WRONLY else 0x80000000)
    )
    if flags & os.O_CREAT and not flags & os.O_EXCL:
        raise ValueError("Secure file creation requires O_EXCL")
    handle = _windows_open(
        _child(dir_fd, path),
        access=access,
        creation=1 if flags & os.O_CREAT else 3,
        directory=False,
        mode=mode if flags & os.O_CREAT else None,
    )
    transferred = False
    try:
        descriptor = msvcrt.open_osfhandle(
            handle, (flags & (os.O_WRONLY | os.O_RDWR)) | os.O_BINARY
        )
        transferred = True
        return descriptor
    finally:
        if not transferred:
            _windows_api().CloseHandle(handle)


def mkdir(path: str | Path, mode: int = 0o700, *, dir_fd: Directory) -> None:
    if isinstance(dir_fd, int):
        os.mkdir(path, mode=mode, dir_fd=dir_fd)
    else:
        os.mkdir(_child(dir_fd, path), mode=mode)


def stat(path: str | Path, *, dir_fd: Directory, follow_symlinks: bool = False) -> os.stat_result:
    if follow_symlinks:
        raise ValueError("Secure metadata reads cannot follow symlinks")
    if isinstance(dir_fd, int):
        return os.stat(path, dir_fd=dir_fd, follow_symlinks=False)
    if sys.platform != "win32":
        raise NotImplementedError("Windows handles require Windows")
    metadata = os.lstat(_child(dir_fd, path))
    if metadata.st_file_attributes & 0x400:
        raise OSError(errno.ELOOP, "Reparse points are not allowed", str(path))
    return metadata


def unlink(path: str | Path, *, dir_fd: Directory) -> None:
    if isinstance(dir_fd, int):
        os.unlink(path, dir_fd=dir_fd)
    else:
        os.unlink(_child(dir_fd, path))


def replace(src: str, dst: str, *, src_dir_fd: Directory, dst_dir_fd: Directory) -> None:
    if isinstance(src_dir_fd, int) and isinstance(dst_dir_fd, int):
        os.replace(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)
    else:
        assert isinstance(src_dir_fd, WindowsDirectory) and isinstance(dst_dir_fd, WindowsDirectory)
        os.replace(_child(src_dir_fd, src), _child(dst_dir_fd, dst))


def link(
    src: str,
    dst: str,
    *,
    src_dir_fd: Directory,
    dst_dir_fd: Directory,
    follow_symlinks: bool = False,
) -> None:
    if follow_symlinks:
        raise ValueError("Secure publication cannot follow symlinks")
    if isinstance(src_dir_fd, int) and isinstance(dst_dir_fd, int):
        os.link(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd, follow_symlinks=False)
    else:
        assert isinstance(src_dir_fd, WindowsDirectory) and isinstance(dst_dir_fd, WindowsDirectory)
        os.link(_child(src_dir_fd, src), _child(dst_dir_fd, dst), follow_symlinks=False)


def chmod(
    path: str,
    mode: int,
    *,
    dir_fd: Directory,
    follow_symlinks: bool = False,
    directory: bool = False,
) -> None:
    if follow_symlinks:
        raise ValueError("Secure permission changes cannot follow symlinks")
    if isinstance(dir_fd, int):
        os.chmod(path, mode, dir_fd=dir_fd, follow_symlinks=False)
    else:
        if sys.platform != "win32":
            raise NotImplementedError("Windows handles require Windows")
        import ctypes
        from ctypes import wintypes

        import win32security

        class FileBasicInfo(ctypes.Structure):
            _fields_ = [
                ("creation", ctypes.c_longlong),
                ("access", ctypes.c_longlong),
                ("write", ctypes.c_longlong),
                ("change", ctypes.c_longlong),
                ("attributes", wintypes.DWORD),
            ]

        kernel = _windows_api()
        kernel.SetFileInformationByHandle.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        kernel.SetFileInformationByHandle.restype = wintypes.BOOL
        handle = _windows_open(
            _child(dir_fd, path), access=0xE0100, creation=3, directory=directory
        )
        try:
            descriptor = _windows_private_descriptor(mode)
            win32security.SetSecurityInfo(
                handle,
                win32security.SE_FILE_OBJECT,
                win32security.OWNER_SECURITY_INFORMATION
                | win32security.DACL_SECURITY_INFORMATION
                | win32security.PROTECTED_DACL_SECURITY_INFORMATION,
                descriptor.GetSecurityDescriptorOwner(),
                cast(Any, None),  # pywin32 允许省略 group。
                descriptor.GetSecurityDescriptorDacl(),
                cast(Any, None),  # pywin32 允许省略 SACL。
            )
            _verify_windows_permissions(handle, descriptor)
            attributes = (wintypes.DWORD * 2)()
            if not kernel.GetFileInformationByHandleEx(
                handle, 9, attributes, ctypes.sizeof(attributes)
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            info = FileBasicInfo()
            info.attributes = (
                (attributes[0] & ~1) if mode & 0o200 else (attributes[0] | 1)
            ) or 0x80
            if not kernel.SetFileInformationByHandle(
                handle, 0, ctypes.byref(info), ctypes.sizeof(info)
            ):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            kernel.CloseHandle(handle)

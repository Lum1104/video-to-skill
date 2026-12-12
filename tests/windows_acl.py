from pathlib import Path


def grant_everyone_access(path: Path, *, inherit: bool = False) -> None:
    import win32security

    flags = "OICI" if inherit else ""
    descriptor = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        f"D:P(A;{flags};FA;;;WD)", win32security.SDDL_REVISION_1
    )
    win32security.SetNamedSecurityInfo(
        str(path),
        win32security.SE_FILE_OBJECT,
        win32security.DACL_SECURITY_INFORMATION | win32security.PROTECTED_DACL_SECURITY_INFORMATION,
        None,
        None,
        descriptor.GetSecurityDescriptorDacl(),
        None,
    )


def assert_everyone_can_read(path: Path) -> None:
    import ntsecuritycon
    import win32security

    descriptor = win32security.GetFileSecurity(str(path), win32security.DACL_SECURITY_INFORMATION)
    acl = descriptor.GetSecurityDescriptorDacl()
    assert acl is not None
    everyone = win32security.CreateWellKnownSid(win32security.WinWorldSid)
    assert any(
        acl.GetAce(index)[0][0] == win32security.ACCESS_ALLOWED_ACE_TYPE
        and acl.GetAce(index)[1] & ntsecuritycon.FILE_READ_DATA
        and acl.GetAce(index)[2] == everyone
        for index in range(acl.GetAceCount())
    )


def assert_private_windows_file(path: Path, *, writable: bool = True) -> None:
    import ntsecuritycon
    import win32api
    import win32con
    import win32security

    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        current_user = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
    finally:
        token.Close()
    descriptor = win32security.GetFileSecurity(
        str(path),
        win32security.OWNER_SECURITY_INFORMATION | win32security.DACL_SECURITY_INFORMATION,
    )
    assert descriptor.GetSecurityDescriptorOwner() == current_user
    assert descriptor.GetSecurityDescriptorControl()[0] & win32security.SE_DACL_PROTECTED
    acl = descriptor.GetSecurityDescriptorDacl()
    assert acl is not None
    assert acl.GetAceCount() == 1
    (kind, flags), permissions, trustee = acl.GetAce(0)
    assert kind == win32security.ACCESS_ALLOWED_ACE_TYPE
    assert not flags & win32security.INHERITED_ACE
    assert trustee == current_user
    assert permissions & ntsecuritycon.FILE_READ_DATA
    assert bool(permissions & ntsecuritycon.FILE_WRITE_DATA) == writable

"""Atomic owner-only writes on Windows. No data is written before ACL creation."""
import os
from contextlib import closing
from pathlib import Path
from uuid import uuid4


def write_private_windows(path: Path, text: str) -> None:
    import win32api
    import win32con
    import win32file
    import win32security as security

    with closing(security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)) as token:
        user = security.GetTokenInformation(token, security.TokenUser)[0]
    acl = security.ACL()
    acl.AddAccessAllowedAce(security.ACL_REVISION, win32file.FILE_ALL_ACCESS, user)
    attrs = security.SECURITY_ATTRIBUTES()
    descriptor = attrs.SECURITY_DESCRIPTOR
    descriptor.SetSecurityDescriptorDacl(True, acl, False)
    descriptor.SetSecurityDescriptorControl(security.SE_DACL_PROTECTED, security.SE_DACL_PROTECTED)
    attrs.SECURITY_DESCRIPTOR = descriptor
    temp = path.with_name(f".private-{uuid4().hex}.tmp")
    handle = win32file.CreateFile(str(temp), win32con.GENERIC_WRITE, 0, attrs,
                                  win32con.CREATE_NEW, win32con.FILE_ATTRIBUTE_NORMAL, None)
    try:
        try:
            data = text.encode("utf-8")
            _, written = win32file.WriteFile(handle, data)
            if written != len(data):
                raise OSError("Incomplete private file write")
            win32file.FlushFileBuffers(handle)
        finally:
            handle.Close()
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)

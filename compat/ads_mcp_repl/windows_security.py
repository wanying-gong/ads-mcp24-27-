"""Owner-only Windows DACLs for local session records and credentials.

Uses the Windows API through ctypes; no pywin32 dependency or shell commands.
Reparse points, foreign owners and unrecognised ACL layouts fail closed.
"""
from __future__ import annotations

import ctypes as C
from ctypes import wintypes as W
from pathlib import Path


def _apis():
    kernel = C.WinDLL('kernel32', use_last_error=True)
    advapi = C.WinDLL('advapi32', use_last_error=True)
    kernel.GetCurrentProcess.restype = W.HANDLE
    kernel.CloseHandle.argtypes = [W.HANDLE]
    kernel.LocalFree.argtypes = [W.HLOCAL]
    advapi.OpenProcessToken.argtypes = [W.HANDLE, W.DWORD, C.POINTER(W.HANDLE)]
    advapi.GetTokenInformation.argtypes = [W.HANDLE, C.c_int, C.c_void_p, W.DWORD, C.POINTER(W.DWORD)]
    advapi.ConvertSidToStringSidW.argtypes = [C.c_void_p, C.POINTER(W.LPWSTR)]
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [W.LPCWSTR, W.DWORD, C.POINTER(C.c_void_p), C.c_void_p]
    advapi.GetNamedSecurityInfoW.argtypes = [W.LPWSTR, C.c_int, W.DWORD, C.POINTER(C.c_void_p), C.c_void_p,
                                          C.POINTER(C.c_void_p), C.c_void_p, C.POINTER(C.c_void_p)]
    advapi.SetNamedSecurityInfoW.argtypes = [W.LPWSTR, C.c_int, W.DWORD, C.c_void_p, C.c_void_p, C.c_void_p, C.c_void_p]
    advapi.GetSecurityDescriptorDacl.argtypes = [C.c_void_p, C.POINTER(W.BOOL), C.POINTER(C.c_void_p), C.POINTER(W.BOOL)]
    advapi.GetSecurityDescriptorControl.argtypes = [C.c_void_p, C.POINTER(W.WORD), C.POINTER(W.DWORD)]
    advapi.GetAce.argtypes = [C.c_void_p, W.DWORD, C.POINTER(C.c_void_p)]
    return kernel, advapi


def _sid_text(advapi, kernel, sid) -> str:
    text = W.LPWSTR()
    if not advapi.ConvertSidToStringSidW(sid, C.byref(text)):
        raise C.WinError(C.get_last_error())
    try:
        return text.value
    finally:
        kernel.LocalFree(C.cast(text, W.HLOCAL))


def current_sid() -> str:
    kernel, advapi = _apis()
    token = W.HANDLE()
    if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), 8, C.byref(token)):
        raise C.WinError(C.get_last_error())
    try:
        size = W.DWORD()
        advapi.GetTokenInformation(token, 1, None, 0, C.byref(size))
        buffer = C.create_string_buffer(size.value)
        if not advapi.GetTokenInformation(token, 1, buffer, size, C.byref(size)):
            raise C.WinError(C.get_last_error())
        return _sid_text(advapi, kernel, C.cast(buffer, C.POINTER(C.c_void_p))[0])
    finally:
        kernel.CloseHandle(token)


def check_path(path: Path) -> None:
    # A junction is not necessarily reported as a symlink by older bundled Python.
    for part in (path.absolute(), *path.absolute().parents):
        info = part.lstat()
        if getattr(info, 'st_file_attributes', 0) & 0x400:
            raise PermissionError(f'Reparse point in private path: {part}')


def _security(path: Path):
    kernel, advapi = _apis()
    owner, dacl, descriptor = C.c_void_p(), C.c_void_p(), C.c_void_p()
    status = advapi.GetNamedSecurityInfoW(str(path), 1, 5, C.byref(owner), None,
                                        C.byref(dacl), None, C.byref(descriptor))
    if status:
        raise C.WinError(status)
    return kernel, advapi, owner, dacl, descriptor


def restrict(path: Path, *, directory: bool) -> None:
    check_path(path)
    sid = current_sid()
    kernel, advapi, owner, _, previous = _security(path)
    try:
        if _sid_text(advapi, kernel, owner) != sid:
            raise PermissionError(f'Private path belongs to another user: {path}')
    finally:
        kernel.LocalFree(previous)
    descriptor = C.c_void_p()
    flags = 'OICI' if directory else ''
    sddl = f'D:P(A;{flags};FA;;;{sid})(A;{flags};FA;;;SY)'
    if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, C.byref(descriptor), None):
        raise C.WinError(C.get_last_error())
    try:
        present, defaulted, dacl = W.BOOL(), W.BOOL(), C.c_void_p()
        if not advapi.GetSecurityDescriptorDacl(descriptor, C.byref(present), C.byref(dacl), C.byref(defaulted)):
            raise C.WinError(C.get_last_error())
        status = advapi.SetNamedSecurityInfoW(str(path), 1, 0x80000004, None, None, dacl, None)
        if status:
            raise C.WinError(status)
    finally:
        kernel.LocalFree(descriptor)
    verify(path)


def verify(path: Path) -> None:
    check_path(path)
    sid = current_sid()
    kernel, advapi, owner, dacl, descriptor = _security(path)
    try:
        if _sid_text(advapi, kernel, owner) != sid or not dacl:
            raise PermissionError(f'Unowned or unrestricted private path: {path}')
        control, revision = W.WORD(), W.DWORD()
        if not advapi.GetSecurityDescriptorControl(descriptor, C.byref(control), C.byref(revision)):
            raise C.WinError(C.get_last_error())
        if not control.value & 0x1000:
            raise PermissionError(f'Private DACL permits inheritance: {path}')
        # ACL header: revision/u8, reserved/u8, bytes/u16, ACE count/u16, reserved/u16.
        count = C.cast(dacl, C.POINTER(C.c_ushort))[2]
        allowed = set()
        for index in range(count):
            ace = C.c_void_p()
            if not advapi.GetAce(dacl, index, C.byref(ace)):
                raise C.WinError(C.get_last_error())
            if C.c_ubyte.from_address(ace.value).value != 0:
                raise PermissionError(f'Unexpected private ACE type: {path}')
            trustee = _sid_text(advapi, kernel, ace.value + 8)
            if trustee not in {sid, 'S-1-5-18'}:
                raise PermissionError(f'Private ACL grants access to another principal: {path}')
            allowed.add(trustee)
        if sid not in allowed:
            raise PermissionError(f'Private ACL does not grant owner access: {path}')
    finally:
        kernel.LocalFree(descriptor)

"""Win32 handles for the checked local capture and private scratch boundaries."""

import ntpath
import os
import re
from contextlib import ExitStack, contextmanager
from ctypes import (POINTER, Structure, WinDLL, WinError, byref, c_int64, c_uint64, create_string_buffer,
                    create_unicode_buffer, get_last_error, sizeof)
from ctypes.wintypes import BOOL, BYTE, DWORD, HANDLE, LPCWSTR, LPWSTR, LPVOID
from pathlib import Path

import msvcrt

KERNEL = WinDLL("kernel32", use_last_error=True)
ADVAPI = WinDLL("advapi32", use_last_error=True)
INVALID = HANDLE(-1).value
READ = 0x80000000
READ_CONTROL = 0x20000
DIRECTORY_ACCESS = 0x20 | 0x80  # FILE_TRAVERSE | FILE_READ_ATTRIBUTES
SHARE_READ = 1
OPEN_EXISTING = 3
NO_FOLLOW = 0x00200000
BACKUP = 0x02000000
DIRECTORY = 0x10
REPARSE_OR_RECALL = 0x400 | 0x1000 | 0x40000 | 0x400000


def _api(dll, name, returns, *parameters):
    function = getattr(dll, name)
    function.argtypes, function.restype = parameters, returns
    return function


_open = _api(KERNEL, "CreateFileW", HANDLE, LPCWSTR, DWORD, DWORD, LPVOID, DWORD, DWORD, HANDLE)
_close = _api(KERNEL, "CloseHandle", BOOL, HANDLE)
close_handle = _close
_info = _api(KERNEL, "GetFileInformationByHandleEx", BOOL, HANDLE, DWORD, LPVOID, DWORD)
_drive = _api(KERNEL, "GetDriveTypeW", DWORD, LPCWSTR)
_device = _api(KERNEL, "QueryDosDeviceW", DWORD, LPCWSTR, LPWSTR, DWORD)
_type = _api(KERNEL, "GetFileType", DWORD, HANDLE)
_process = _api(KERNEL, "GetCurrentProcess", HANDLE)
_free = _api(KERNEL, "LocalFree", LPVOID, LPVOID)
_token = _api(ADVAPI, "OpenProcessToken", BOOL, HANDLE, DWORD, POINTER(HANDLE))
_token_info = _api(ADVAPI, "GetTokenInformation", BOOL, HANDLE, DWORD, LPVOID, DWORD, POINTER(DWORD))
_sid_string = _api(ADVAPI, "ConvertSidToStringSidW", BOOL, LPVOID, POINTER(LPWSTR))
_from_sddl = _api(ADVAPI, "ConvertStringSecurityDescriptorToSecurityDescriptorW", BOOL,
                  LPCWSTR, DWORD, POINTER(LPVOID), POINTER(DWORD))
_to_sddl = _api(ADVAPI, "ConvertSecurityDescriptorToStringSecurityDescriptorW", BOOL,
                LPVOID, DWORD, DWORD, POINTER(LPWSTR), POINTER(DWORD))
_security = _api(ADVAPI, "GetSecurityInfo", DWORD, HANDLE, DWORD, DWORD, LPVOID, LPVOID,
                 LPVOID, LPVOID, POINTER(LPVOID))
_mkdir = _api(KERNEL, "CreateDirectoryW", BOOL, LPCWSTR, LPVOID)


class Basic(Structure):
    _fields_ = [(key, c_int64) for key in ("created", "accessed", "written", "changed")] + [
        ("attributes", DWORD),
    ]


class Identity(Structure):
    _fields_ = [("volume", c_uint64), ("value", BYTE * 16)]


class SecurityAttributes(Structure):
    _fields_ = [("size", DWORD), ("descriptor", LPVOID), ("inherit", BOOL)]


def check(ok):
    if not ok:
        raise WinError(get_last_error())


def get_info(handle, category, structure):
    value = structure()
    check(_info(handle, category, byref(value), sizeof(value)))
    return value


def current_sid():
    handle = HANDLE()
    check(_token(_process(), 8, byref(handle)))
    try:
        size = DWORD()
        _token_info(handle, 1, None, 0, byref(size))  # TokenUser
        buffer = create_string_buffer(size.value)
        check(_token_info(handle, 1, buffer, size, byref(size)))
        sid = LPVOID.from_buffer(buffer).value  # TOKEN_USER starts with SID_AND_ATTRIBUTES.Sid
        string = LPWSTR()
        check(_sid_string(sid, byref(string)))
        try:
            return string.value
        finally:
            _free(string)
    finally:
        _close(handle)


def security_string(handle):
    descriptor = LPVOID()
    # SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION
    result = _security(handle, 1, 5, None, None, None, None, byref(descriptor))
    if result:
        raise WinError(result)
    try:
        string = LPWSTR()
        check(_to_sddl(descriptor, 1, 5, byref(string), None))
        try:
            return string.value
        finally:
            _free(string)
    finally:
        _free(descriptor)


def create_private_directory(path, sddl):
    descriptor = LPVOID()
    check(_from_sddl(sddl, 1, byref(descriptor), None))
    try:
        attributes = SecurityAttributes(sizeof(SecurityAttributes), descriptor, False)
        if not _mkdir(str(path), byref(attributes)):
            error = get_last_error()
            if error != 183:  # ERROR_ALREADY_EXISTS
                raise WinError(error)
            return False
        return True
    finally:
        _free(descriptor)


def local_path(value, parent=None):
    text = os.fspath(value).replace("/", "\\")
    drive, rest = ntpath.splitdrive(text)
    if (not text or text.startswith("\\") or (drive and not re.fullmatch(r"[A-Za-z]:", drive))
            or (drive and not rest.startswith("\\")) or ":" in rest or "\x00" in rest):
        raise ValueError("unsafe_local_path")
    parts = rest.strip("\\").split("\\")
    if any(ntpath.isreserved(part) for part in parts if part not in ("", ".", "..")):
        raise ValueError("unsafe_local_path")
    if not drive:
        text = ntpath.join(str(parent or Path.cwd()), text)
    return Path(ntpath.normpath(text))


def _physical_root(anchor):
    volume = create_unicode_buffer(32768)
    if not _device(anchor[:2], volume, len(volume)):
        raise ValueError("unsupported_volume")
    target = volume.value
    if not re.fullmatch(r"\\Device\\HarddiskVolume[0-9]+", target, re.IGNORECASE) or _drive(anchor) != 3:
        raise ValueError("unsupported_volume")
    return "\\\\?\\GLOBALROOT" + target + "\\"


def open_handle(path, access, share=SHARE_READ, disposition=OPEN_EXISTING):
    handle = _open(str(path), access, share, None, disposition, NO_FOLLOW | BACKUP, None)
    if handle == INVALID:
        raise WinError(get_last_error())
    return handle


@contextmanager
def guarded(path, *, directory=False, security=False, transfer=False, export_parent=None):
    """Pin each nonredirected ancestor before opening the next component."""
    path = local_path(path)
    physical = _physical_root(path.anchor)
    parts = path.parts[1:]
    with ExitStack() as parents:
        for index in range(len(parts) + 1):
            final = index == len(parts)
            folder = directory or not final
            component = physical + "\\".join(parts[:index])
            access = DIRECTORY_ACCESS if folder else READ
            if final and security:
                access |= READ_CONTROL
            # Rename needs FILE_SHARE_WRITE on the destination directory. Keep delete denied.
            target_dir = folder and export_parent is not None and Path(*path.parts[:index + 1]) == export_parent
            handle = open_handle(component, access, 3 if target_dir else SHARE_READ)
            try:
                attributes = get_info(handle, 0, Basic).attributes  # FileBasicInfo
                if attributes & REPARSE_OR_RECALL or bool(attributes & DIRECTORY) != folder or _type(handle) != 1:
                    raise ValueError("unsupported_file_kind")
            except BaseException:
                _close(handle)
                raise
            if final and transfer:
                # Caller receives ownership only after all checks succeeded.
                yield handle
            else:
                parents.callback(_close, handle)
                if final:
                    yield handle

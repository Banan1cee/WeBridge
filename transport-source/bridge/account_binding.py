"""Verify WeChat's account from Windows file usage, without opening the process."""

import ctypes
import os
from pathlib import Path


class _FileUsers(ctypes.Structure):
    _fields_ = [('count', ctypes.c_uint32), ('pids', ctypes.c_size_t * 256)]


def _file_users(path):
    """Query FileProcessIdsUsingFileInformation on an existing local database."""
    import win32file
    query = ctypes.WinDLL('ntdll').NtQueryInformationFile
    query.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32]
    query.restype = ctypes.c_long
    # FILE_READ_ATTRIBUTES, allow other handles to read, write and delete.
    handle = win32file.CreateFile(str(path), 0x80, 7, None, 3, 0, None)
    try:
        result = _FileUsers()
        io = (ctypes.c_size_t * 2)()
        status = query(int(handle), io, ctypes.byref(result), ctypes.sizeof(result), 47)
        if status != 0 or result.count > len(result.pids):
            raise OSError('Windows file usage unavailable')
        return set(result.pids[:result.count]) - {0, os.getpid()}
    finally:
        handle.Close()


def database_owner(pid, account_dir):
    """True only with independent DB matches, False on conflict, None if unavailable."""
    if not pid or not account_dir:
        return None
    profile = Path(account_dir)
    if not profile.is_absolute() or str(profile).startswith('\\\\'):
        return None
    try:
        from pywintypes import error as WindowsError
    except ImportError:
        return None
    try:
        evidence = set()
        checked = False
        for other in profile.parent.iterdir():
            storage = other / 'db_storage'
            if not storage.is_dir():
                continue
            for relative in ('session/session.db', 'contact/contact.db', 'message/message_0.db'):
                path = storage / relative
                if not path.is_file():
                    continue
                if path.resolve(strict=True) != path:
                    return None
                users = _file_users(path)
                if other == profile:
                    checked = True
                if pid not in users:
                    continue
                if other != profile:
                    return False
                evidence.add(relative)
        if len(evidence) >= 2 and 'session/session.db' in evidence:
            return True
        return False if checked and not evidence else None
    except (OSError, WindowsError, AttributeError, ImportError, RuntimeError):
        return None

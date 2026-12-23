"""Link detection that also sees NTFS junctions and other reparse points.

Also the handle primitives Windows walkers use where POSIX code relies on
``dir_fd`` and ``O_NOFOLLOW``: :func:`hold_directories` and :func:`open_beneath`
look each name up in its parent's handle, never by path, and open a link,
junction or other reparse point itself; :func:`list_directory` and
:func:`reparse_tag` read a directory and classify an entry through its handle.
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import functools
import os
import stat
import struct
import threading
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

_FILE_ATTRIBUTE_REPARSE_POINT = 0x400

FILE_LIST_DIRECTORY = 0x1
FILE_TRAVERSE = 0x20
FILE_READ_ATTRIBUTES = 0x80
FILE_WRITE_ATTRIBUTES = 0x100
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
DELETE = 0x00010000
SHARE_READ_WRITE = 0x3
SHARE_ALL = 0x7  # read | write | delete
CREATE_NEW = 1
OPEN_EXISTING = 3
FILE_ATTRIBUTE_NORMAL = 0x80
FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_INVALID_HANDLE = ctypes.c_void_p(-1).value


class LinkComponentError(OSError):
    """A directory component of a walked path is a link, junction or other reparse point.

    *component* is empty when an already opened directory became one mid-walk.
    """

    def __init__(self, component: str) -> None:
        super().__init__(errno.ELOOP, "path component is a link or reparse point", component)
        self.component = component


class AliasedNameError(OSError):
    """An opened entry is stored under another name than requested, e.g. an 8.3 short name.

    *stored* is ``None`` when the entry no longer has the requested name, e.g. it
    was renamed while it was being checked.
    """

    def __init__(self, requested: str, stored: str | None) -> None:
        if stored is None:
            reason = "entry was renamed while it was opened"
        else:
            reason = f"entry is stored as {stored!r}"
        super().__init__(errno.EINVAL, reason, requested)
        self.stored = stored


def is_link_or_reparse(entry: Path | os.DirEntry[str]) -> bool:
    """Return whether ``entry`` is a symlink, junction or other reparse point.

    ``is_symlink()`` misses NTFS directory junctions, which redirect a
    containment walk outside its root just like a symlink. Unreadable entries
    count as links so containment checks fail closed.
    """
    try:
        if entry.is_symlink() or entry.is_junction():
            return True
        info = entry.lstat() if isinstance(entry, Path) else entry.stat(follow_symlinks=False)
    except OSError:
        return True
    return is_reparse_stat(info)


def is_reparse_stat(info: os.stat_result) -> bool:
    """Return whether an ``lstat``/``fstat`` result describes a reparse point."""
    return bool(getattr(info, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT)


@functools.cache
def kernel32() -> ctypes.WinDLL:  # type: ignore[name-defined]
    """Return ``kernel32`` loaded so ``ctypes.get_last_error`` reports its failures."""
    return ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]


def create_file_fd(path: Path, access: int, share: int, disposition: int, flags: int) -> int:
    """Call ``CreateFileW`` and return the handle as a C runtime fd (closed by ``os.close``).

    :param path: Entry to open or create.
    :param access: Desired access, e.g. ``DELETE | FILE_READ_ATTRIBUTES``.
    :param share: Share mode; leave out ``FILE_SHARE_DELETE`` to pin the entry's name.
    :param disposition: ``OPEN_EXISTING`` or ``CREATE_NEW``.
    :param flags: Attributes and flags, e.g. ``FILE_FLAG_OPEN_REPARSE_POINT``.
    :raises OSError: With the Windows error mapped to ``errno``.
    """
    import msvcrt
    from ctypes import wintypes

    kernel = kernel32()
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
    handle = kernel.CreateFileW(str(path), access, share, None, disposition, flags, None)
    if handle in (None, _INVALID_HANDLE):
        error = ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]
        error.filename = str(path)
        raise error
    fd_flags = (os.O_WRONLY if access & GENERIC_WRITE else os.O_RDONLY) | os.O_BINARY  # type: ignore[attr-defined]
    return msvcrt.open_osfhandle(handle, fd_flags)  # type: ignore[attr-defined]


def open_handle(path: Path, access: int, *, follow: bool = False) -> int:
    """Open an existing file or directory by path as an fd that pins its name.

    The share mode leaves out delete access, so while the fd is open nobody can
    rename or delete the entry. Windows skips share checks for an attribute-only
    open, so *access* must carry a data right such as ``FILE_TRAVERSE``.
    Unless *follow*, a link or junction is opened itself, not its target.

    :param path: Entry to open, e.g. a trusted walk root.
    :param access: Desired access; include ``FILE_READ_ATTRIBUTES`` to ``os.fstat`` it.
    :param follow: Open what a link points to instead of the link.
    :raises OSError: When the entry is missing or cannot be opened.
    """
    flags = FILE_FLAG_BACKUP_SEMANTICS | (0 if follow else FILE_FLAG_OPEN_REPARSE_POINT)
    return create_file_fd(path, access, SHARE_READ_WRITE, OPEN_EXISTING, flags)


class _UnicodeString(ctypes.Structure):
    _fields_ = [
        ("Length", ctypes.c_uint16),
        ("MaximumLength", ctypes.c_uint16),
        ("Buffer", ctypes.c_void_p),
    ]


class _ObjectAttributes(ctypes.Structure):
    _fields_ = [
        ("Length", ctypes.c_uint32),
        ("RootDirectory", ctypes.c_void_p),
        ("ObjectName", ctypes.POINTER(_UnicodeString)),
        ("Attributes", ctypes.c_uint32),
        ("SecurityDescriptor", ctypes.c_void_p),
        ("SecurityQualityOfService", ctypes.c_void_p),
    ]


class _IoStatusBlock(ctypes.Structure):
    _fields_ = [("Status", ctypes.c_void_p), ("Information", ctypes.c_size_t)]


_SYNCHRONIZE = 0x00100000
_OBJ_CASE_INSENSITIVE = 0x40
_OBJ_DONT_REPARSE = 0x1000
_FILE_OPEN = 1
_FILE_OPEN_IF = 3
_FILE_COMPLETE_IF_OPLOCKED = 0x100
_STATUS_OPLOCK_BREAK_IN_PROGRESS = 0x108
_FILE_DIRECTORY_FILE = 1
_FILE_NON_DIRECTORY_FILE = 0x40
_FILE_SYNCHRONOUS_IO_NONALERT = 0x20
_FILE_OPEN_REPARSE_POINT = 0x00200000
_FILE_ATTRIBUTE_TAG_INFO = 9
_FILE_FULL_DIRECTORY_INFO = 14
_FILE_FULL_DIRECTORY_RESTART_INFO = 15
_ERROR_NO_MORE_FILES = 18
_ERROR_SHARING_VIOLATION = 32
_ERROR_INVALID_NAME = 123
_ERROR_MORE_DATA = 234
_ERROR_OPERATION_ABORTED = 995
_ERROR_CANT_RESOLVE_FILENAME = 1921
_ERROR_REPARSE_POINT_ENCOUNTERED = 4395
_FILE_NORMALIZED_NAME_INFO = 24
_CSTR_EQUAL = 2
_MAX_NAME_UNITS = 255
_MAX_PATH_BYTES = 32767 * 2
_FILE_DISPOSITION_INFO = 4
_FILE_DISPOSITION_INFO_EX = 21
# FILE_DISPOSITION_FLAG_DELETE | _POSIX_SEMANTICS | _IGNORE_READONLY_ATTRIBUTE: the name
# goes at once, as with unlink, and a read-only file is removed like any other.
_DISPOSITION_FLAGS = 0x1 | 0x2 | 0x10
# Filesystems without the extended disposition (FAT, some network shares) answer these.
_EX_UNSUPPORTED = (1, 50, 87)  # invalid function, not supported, invalid parameter
# ERROR_INVALID_FUNCTION, ERROR_NOT_SUPPORTED, ERROR_INVALID_PARAMETER: no normalized names.
_NAME_QUERY_UNSUPPORTED = (1, 50, 87)
_FILE_INTERNAL_INFORMATION = 6
_FILE_RENAME_INFORMATION = 10
_FILE_LINK_INFORMATION = 11
_THREAD_TERMINATE = 1
# How long a rename may wait for another process to give up an oplock.
_RENAME_SECONDS = 1.6
_FILE_ID_BOTH_DIRECTORY_INFORMATION = 37
# FILE_ID_BOTH_DIR_INFORMATION: FileNameLength at 60, FileId at 96, FileName at 104.
_ID_BOTH_DIR_NAME_LENGTH = 60
_ID_BOTH_DIR_FILE_ID = 96
_ID_BOTH_DIR_NAME = 104
# FILE_FULL_DIR_INFO: NextEntryOffset at 0, FileNameLength at 60, FileName at 68.
_DIR_ENTRY_NAME_LENGTH = 60
_DIR_ENTRY_NAME = 68


@functools.cache
def _ntdll() -> ctypes.WinDLL:  # type: ignore[name-defined]
    ntdll = ctypes.WinDLL("ntdll")  # type: ignore[attr-defined]
    ntdll.NtCreateFile.argtypes = [
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_uint32,
        ctypes.POINTER(_ObjectAttributes),
        ctypes.POINTER(_IoStatusBlock),
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
    ]
    ntdll.NtCreateFile.restype = ctypes.c_int32
    ntdll.NtQueryDirectoryFile.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(_IoStatusBlock),
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_int,
        ctypes.c_ubyte,
        ctypes.POINTER(_UnicodeString),
        ctypes.c_ubyte,
    ]
    ntdll.NtQueryDirectoryFile.restype = ctypes.c_int32
    ntdll.NtQueryInformationFile.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_IoStatusBlock),
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_int,
    ]
    ntdll.NtQueryInformationFile.restype = ctypes.c_int32
    ntdll.NtSetInformationFile.argtypes = ntdll.NtQueryInformationFile.argtypes
    ntdll.NtSetInformationFile.restype = ctypes.c_int32
    ntdll.RtlNtStatusToDosError.argtypes = [ctypes.c_int32]
    ntdll.RtlNtStatusToDosError.restype = ctypes.c_uint32
    return ntdll


def _os_handle(fd: int) -> int:
    import msvcrt

    return msvcrt.get_osfhandle(fd)  # type: ignore[attr-defined,no-any-return]


def open_beneath(
    directory: int,
    name: str,
    access: int,
    *,
    share: int = SHARE_READ_WRITE,
    create_directory: bool = False,
    create_file: bool = False,
    wait_for_oplock: bool = True,
) -> int:
    """Open *name* inside the directory *directory* holds, never following a link.

    The name is looked up in that directory object itself, not by path: a parent
    renamed, replaced or turned into a junction after it was opened cannot
    redirect the open. A link, junction or other reparse point named *name* is
    opened itself. An empty *name* opens the directory again, e.g. with other access.

    :param directory: fd of an open directory, e.g. from :func:`hold_directories`.
    :param name: One entry name exactly as stored, e.g. ``"main.py"``; no separators.
    :param access: Desired access, e.g. ``DELETE | FILE_READ_ATTRIBUTES``.
    :param share: Share mode for the new handle.
    :param wait_for_oplock: ``False`` reports a file whose holder has yet to give up its oplock
        as a sharing violation; Windows otherwise waits for the holder, however long.
    :returns: A C runtime fd for synchronous I/O, closed by ``os.close``.
    :raises OSError: With the Windows error mapped to ``errno``.
    """
    if name and not is_plain_name(name):
        raise OSError(errno.EINVAL, os.strerror(errno.EINVAL), name)
    if len(_utf16(name)) > _MAX_NAME_UNITS * 2:
        raise OSError(errno.ENAMETOOLONG, os.strerror(errno.ENAMETOOLONG), name)
    kind = (
        _FILE_DIRECTORY_FILE
        if create_directory
        else _FILE_NON_DIRECTORY_FILE
        if create_file
        else 0
    )
    fd = _open_relative(
        directory,
        name,
        access,
        share,
        kind,
        create=create_directory or create_file,
        wait_for_oplock=wait_for_oplock,
    )
    if name:
        try:
            _check_stored_name(directory, fd, name)
        except BaseException:
            os.close(fd)
            raise
    return fd


def _open_relative(
    directory: int,
    path: str,
    access: int,
    share: int,
    kind: int,
    *,
    create: bool = False,
    wait_for_oplock: bool = True,
) -> int:
    """Open *path* below the directory *directory* holds; Windows refuses a link on the way."""
    import msvcrt

    ntdll = _ntdll()
    path_buffer, object_name = _unicode_string(_utf16(path))
    attributes = _ObjectAttributes(
        ctypes.sizeof(_ObjectAttributes),
        _os_handle(directory),
        ctypes.pointer(object_name),
        _OBJ_CASE_INSENSITIVE | _OBJ_DONT_REPARSE,
        None,
        None,
    )
    handle = ctypes.c_void_p()
    status = ntdll.NtCreateFile(
        ctypes.byref(handle),
        access | _SYNCHRONIZE,
        ctypes.byref(attributes),
        ctypes.byref(_IoStatusBlock()),
        None,
        0,
        share,
        _FILE_OPEN_IF if create else _FILE_OPEN,
        _FILE_OPEN_REPARSE_POINT
        | _FILE_SYNCHRONOUS_IO_NONALERT
        | (0 if wait_for_oplock else _FILE_COMPLETE_IF_OPLOCKED)
        | kind,
        None,
        0,
    )
    del path_buffer  # kept alive until the call returns
    if status < 0:
        raise _name_error(status, path)
    if status == _STATUS_OPLOCK_BREAK_IN_PROGRESS:
        # Opened, but using the handle would wait for the holder.
        _close_handle(handle)
        raise _windows_error(_ERROR_SHARING_VIOLATION, path)
    try:
        return msvcrt.open_osfhandle(handle.value, os.O_RDONLY | os.O_BINARY)  # type: ignore[attr-defined,no-any-return]
    except BaseException:
        _close_handle(handle)
        raise


@contextlib.contextmanager
def hold_beneath(base: Path, parts: Sequence[str]) -> Iterator[int]:
    """Hold *base*, which may be a link, and the directory *parts* leads to; yield its fd.

    Like :func:`hold_directories`, with one open for the whole path instead of one for each
    part, for callers that do this many times a second. Never waits for an oplock.

    :raises LinkComponentError: When a part is a link, junction or other reparse point.
    :raises NotADirectoryError: When the path leads to a file.
    :raises OSError: When a part is missing or cannot be opened.
    """
    path = "\\".join(parts)
    if not all(map(is_plain_name, parts)):
        raise OSError(errno.EINVAL, os.strerror(errno.EINVAL), path)
    access = FILE_TRAVERSE | FILE_READ_ATTRIBUTES
    with contextlib.ExitStack() as stack:
        fd = open_handle(base, access, follow=True)
        stack.callback(os.close, fd)
        if parts:
            fd = _open_relative(fd, path, access, SHARE_READ_WRITE, 0, wait_for_oplock=False)
            stack.callback(os.close, fd)
        info = os.fstat(fd)
        if is_reparse_stat(info):
            raise LinkComponentError(path)
        if not stat.S_ISDIR(info.st_mode):
            raise NotADirectoryError(errno.ENOTDIR, os.strerror(errno.ENOTDIR), path)
        yield fd


class _NameInformation(ctypes.Structure):
    """``FILE_RENAME_INFORMATION`` and ``FILE_LINK_INFORMATION``; the name follows the length."""

    _fields_ = [
        ("ReplaceIfExists", ctypes.c_ubyte),
        ("RootDirectory", ctypes.c_void_p),
        ("FileNameLength", ctypes.c_uint32),
    ]


@contextlib.contextmanager
def cancelled_after(seconds: float) -> Iterator[None]:
    """After *seconds*, cancel the Windows calls this thread waits in until the block ends."""
    from ctypes import wintypes

    kernel = kernel32()
    kernel.OpenThread.restype = wintypes.HANDLE
    kernel.CancelSynchronousIo.argtypes = [wintypes.HANDLE]
    thread = ctypes.c_void_p(
        kernel.OpenThread(_THREAD_TERMINATE, False, kernel.GetCurrentThreadId())
    )
    ending = threading.Lock()
    ended = threading.Event()

    def cancel() -> None:
        wait = seconds
        while not ended.wait(wait):
            with ending:  # Never a call after the block.
                if not ended.is_set():
                    kernel.CancelSynchronousIo(thread)
            # The thread may have been between two calls; the next one can wait as well.
            wait = 0.05

    timer = threading.Thread(target=cancel, daemon=True)
    timer.start()
    try:
        yield
    finally:
        with ending:
            ended.set()
        timer.join()
        _close_handle(thread)


def rename_beneath(fd: int, directory: int, name: str) -> None:
    """Move the entry *fd* holds into the directory *directory* holds, replacing a file there.

    Waits at most :data:`_RENAME_SECONDS` for the holder of an oplock on the replaced file
    or on a file below a moved directory: Windows has no flag against that wait.

    :param fd: fd opened with ``DELETE`` access.
    :raises OSError: With the Windows error mapped to ``errno``.
    """
    with cancelled_after(_RENAME_SECONDS):
        _name_beneath(fd, directory, name, _FILE_RENAME_INFORMATION, replace=True)


def link_beneath(fd: int, directory: int, name: str) -> None:
    """Give the file *fd* holds a second name in the directory *directory* holds.

    :raises FileExistsError: When the directory has an entry *name*.
    :raises OSError: With the Windows error mapped to ``errno``.
    """
    _name_beneath(fd, directory, name, _FILE_LINK_INFORMATION, replace=False)


def _name_beneath(fd: int, directory: int, name: str, info_class: int, *, replace: bool) -> None:
    if not is_plain_name(name):
        raise OSError(errno.EINVAL, os.strerror(errno.EINVAL), name)
    ntdll = _ntdll()
    encoded = _utf16(name)
    offset = _NameInformation.FileNameLength.offset + 4
    header = bytes(_NameInformation(replace, _os_handle(directory), len(encoded)))[:offset]
    buffer = ctypes.create_string_buffer(header + encoded, offset + len(encoded) + 8)
    status = ntdll.NtSetInformationFile(
        _os_handle(fd), ctypes.byref(_IoStatusBlock()), buffer, len(buffer), info_class
    )
    if status < 0:
        raise _name_error(status, name)


def _name_error(status: int, name: str) -> OSError:
    """Return the error for a failed call on *name* inside an open directory."""
    code = _ntdll().RtlNtStatusToDosError(status)
    if code == _ERROR_INVALID_NAME:
        # A name with characters Windows cannot store (* ? < > | ") names no entry.
        return FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), name)
    if code == _ERROR_REPARSE_POINT_ENCOUNTERED:
        return LinkComponentError(name)
    if code == _ERROR_CANT_RESOLVE_FILENAME:
        # The directory itself became a link or junction after it was opened.
        return LinkComponentError("")
    if code == _ERROR_OPERATION_ABORTED:
        # Given up on after a wait: no sharing violation, which callers would try again.
        return OSError(errno.EBUSY, os.strerror(errno.EBUSY), name)
    return _windows_error(code, name)


def _windows_error(code: int, name: str) -> OSError:
    error: OSError = ctypes.WinError(code)  # type: ignore[attr-defined]
    error.filename = name
    return error


def _unicode_string(encoded: bytes) -> tuple[ctypes.Array[ctypes.c_char], _UnicodeString]:
    """Return a buffer holding *encoded* (UTF-16) and a ``UNICODE_STRING`` over it."""
    buffer = ctypes.create_string_buffer(encoded, len(encoded) + 2)
    return buffer, _UnicodeString(len(encoded), len(encoded) + 2, ctypes.addressof(buffer))


def _check_stored_name(directory: int, fd: int, name: str) -> None:
    """Refuse the entry *fd* holds unless it is stored as *name*, ignoring case.

    Where the file system does not report normalized names, e.g. older SMB
    servers, the parent directory's listing for *name* is checked instead.

    :param directory: fd of the directory *name* was opened in.
    :param fd: fd of the opened entry.
    :param name: The requested entry name.
    :raises AliasedNameError: When the entry is stored under another name.
    :raises OSError: When neither the name nor the listing can be checked.
    """
    try:
        stored = _stored_name(fd)
    except OSError as exc:
        if getattr(exc, "winerror", None) not in _NAME_QUERY_UNSUPPORTED:
            raise
        stored = _listed_name(directory, fd, name)
    if not _same_name(stored, name):
        raise AliasedNameError(name, stored)


def _listed_name(directory: int, fd: int, name: str) -> str:
    """Return the long name the directory lists for *name*, if it is the entry *fd* holds.

    A directory query for an 8.3 short name matches its entry but returns the
    long name. The file ids must match, so an entry renamed onto *name* after
    the open cannot stand in for the opened one.

    :raises AliasedNameError: When *name* now lists another entry or none.
    :raises OSError: When the listing or a file id is unavailable.
    """
    listing = open_beneath(directory, "", FILE_LIST_DIRECTORY, share=SHARE_ALL)
    try:
        listed_id, listed = _list_one(listing, name)
    except FileNotFoundError:
        raise AliasedNameError(name, None) from None
    finally:
        os.close(listing)
    opened_id = _file_id(fd)
    # 0 and all-ones are the documented "no id" values; neither can prove the entry.
    if {listed_id, opened_id} & {0, 0xFFFFFFFFFFFFFFFF}:
        raise OSError(errno.EOPNOTSUPP, "file ids are not available to check the name", name)
    if listed_id != opened_id:
        raise AliasedNameError(name, None)
    return listed


def _list_one(listing: int, name: str) -> tuple[int, str]:
    """Return the file id and long name of the one entry *name* matches in *listing*.

    :param listing: fd of a directory opened with ``FILE_LIST_DIRECTORY``.
    :raises OSError: When nothing matches or the directory cannot be queried.
    """
    ntdll = _ntdll()
    pattern_buffer, pattern = _unicode_string(_utf16(name))
    buffer = ctypes.create_string_buffer(_ID_BOTH_DIR_NAME + _MAX_NAME_UNITS * 2 + 8)
    status = ntdll.NtQueryDirectoryFile(
        _os_handle(listing),
        None,
        None,
        None,
        ctypes.byref(_IoStatusBlock()),
        buffer,
        len(buffer),
        _FILE_ID_BOTH_DIRECTORY_INFORMATION,
        True,
        ctypes.byref(pattern),
        True,
    )
    del pattern_buffer  # kept alive until the call returns
    if status < 0:
        raise ctypes.WinError(ntdll.RtlNtStatusToDosError(status))  # type: ignore[attr-defined]
    (length,) = struct.unpack_from("<I", buffer, _ID_BOTH_DIR_NAME_LENGTH)
    (file_id,) = struct.unpack_from("<Q", buffer, _ID_BOTH_DIR_FILE_ID)
    raw = buffer.raw[_ID_BOTH_DIR_NAME : _ID_BOTH_DIR_NAME + length]
    return int(file_id), raw.decode("utf-16-le", "surrogatepass")


def _file_id(fd: int) -> int:
    """Return the file id (``FileInternalInformation``) of the entry *fd* holds.

    :raises OSError: When the handle cannot be queried.
    """
    ntdll = _ntdll()
    buffer = ctypes.create_string_buffer(8)
    status = ntdll.NtQueryInformationFile(
        _os_handle(fd),
        ctypes.byref(_IoStatusBlock()),
        buffer,
        len(buffer),
        _FILE_INTERNAL_INFORMATION,
    )
    if status < 0:
        raise ctypes.WinError(ntdll.RtlNtStatusToDosError(status))  # type: ignore[attr-defined]
    (file_id,) = struct.unpack("<Q", buffer.raw)
    return int(file_id)


def _utf16(name: str) -> bytes:
    """Encode *name* as Windows stores it; lone surrogates pass through."""
    return name.encode("utf-16-le", "surrogatepass")


def _close_handle(handle: ctypes.c_void_p) -> None:
    close = kernel32().CloseHandle
    close.argtypes = [ctypes.c_void_p]
    close(handle)


def _stored_name(fd: int) -> str:
    """Return the stored last component of the entry *fd* holds, e.g. its long name.

    ``FileNormalizedNameInfo`` reports the long name even when the handle was
    opened through an 8.3 short name, and a hard link's own name.

    :raises OSError: When the name cannot be queried.
    """
    size = 1024
    while True:
        buffer = ctypes.create_string_buffer(size)
        if _get_info(fd, _FILE_NORMALIZED_NAME_INFO, buffer):
            break
        error = ctypes.get_last_error()  # type: ignore[attr-defined]
        if error != _ERROR_MORE_DATA or size > _MAX_PATH_BYTES:
            raise ctypes.WinError(error)  # type: ignore[attr-defined]
        size = _MAX_PATH_BYTES + 8
    (length,) = struct.unpack_from("<I", buffer, 0)
    path = ctypes.string_at(ctypes.addressof(buffer) + 4, length)
    return path.decode("utf-16-le", "surrogatepass").rsplit("\\", 1)[-1]


def _same_name(stored: str, requested: str) -> bool:
    """Compare two entry names the way NTFS does by default: ordinal, ignoring case."""
    from ctypes import wintypes

    compare = kernel32().CompareStringOrdinal
    compare.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_int,
        ctypes.c_wchar_p,
        ctypes.c_int,
        wintypes.BOOL,
    ]
    compare.restype = ctypes.c_int
    units = len(_utf16(stored)) // 2, len(_utf16(requested)) // 2
    return compare(stored, units[0], requested, units[1], True) == _CSTR_EQUAL


def _get_info(fd: int, info_class: int, buffer: ctypes.Array[ctypes.c_char]) -> bool:
    from ctypes import wintypes

    get_info = kernel32().GetFileInformationByHandleEx
    get_info.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    get_info.restype = wintypes.BOOL
    return bool(get_info(_os_handle(fd), info_class, buffer, len(buffer)))


def reparse_tag(fd: int) -> int:
    """Return the reparse tag of the entry *fd* holds, or ``0`` when it is no reparse point.

    ``os.fstat`` leaves ``st_reparse_tag`` at ``0`` for a handle, so this asks the handle.

    :raises OSError: When the handle cannot be queried.
    """
    buffer = ctypes.create_string_buffer(8)  # FILE_ATTRIBUTE_TAG_INFO
    if not _get_info(fd, _FILE_ATTRIBUTE_TAG_INFO, buffer):
        raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]
    attributes, tag = struct.unpack("<II", buffer.raw)
    return tag if attributes & _FILE_ATTRIBUTE_REPARSE_POINT else 0


def remove_by_handle(fd: int) -> None:
    """Mark the entry *fd* holds for deletion; it goes when the last handle closes.

    :raises OSError: With ``ENOTEMPTY`` for a non-empty directory, or the mapped error.
    """
    import msvcrt
    from ctypes import wintypes

    set_info = kernel32().SetFileInformationByHandle
    set_info.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    set_info.restype = wintypes.BOOL
    handle = msvcrt.get_osfhandle(fd)  # type: ignore[attr-defined]
    flags = wintypes.DWORD(_DISPOSITION_FLAGS)
    if set_info(handle, _FILE_DISPOSITION_INFO_EX, ctypes.byref(flags), ctypes.sizeof(flags)):
        return
    error = ctypes.get_last_error()  # type: ignore[attr-defined]
    if error in _EX_UNSUPPORTED:
        delete = ctypes.c_ubyte(1)
        if set_info(handle, _FILE_DISPOSITION_INFO, ctypes.byref(delete), 1):
            return
        error = ctypes.get_last_error()  # type: ignore[attr-defined]
    raise ctypes.WinError(error)  # type: ignore[attr-defined]


def delete_entry(
    parent: int,
    name: str,
    *,
    contents: Callable[[int], None] | None,
    wait_for_oplock: bool = True,
) -> tuple[os.stat_result, int]:
    """Remove *name* from the directory *parent* holds; a link goes itself, never its target.

    The entry is classified and removed through one handle, which also keeps others from
    renaming it meanwhile.

    :param name: The entry's name as stored, e.g. ``"main.py"``.
    :param contents: Empties a plain directory, given its fd, before it is removed; ``None``
        leaves that out, so only an empty one goes.
    :param wait_for_oplock: As for :func:`open_beneath`.
    :returns: What the entry was: its ``os.fstat`` result and its :func:`reparse_tag`.
    :raises OSError: When the entry or part of its contents cannot be removed.
    """
    access = DELETE | FILE_READ_ATTRIBUTES
    fd = open_beneath(parent, name, access, wait_for_oplock=wait_for_oplock)
    try:
        info = os.fstat(fd)
        tag = reparse_tag(fd)
        if contents is not None and stat.S_ISDIR(info.st_mode) and not tag:
            contents(fd)
        remove_by_handle(fd)
    finally:
        os.close(fd)
    return info, tag


def list_directory(fd: int) -> list[str]:
    """Return the entry names of the directory *fd* holds; see :func:`iter_directory`."""
    return list(iter_directory(fd))


def iter_directory(fd: int) -> Iterator[str]:
    """Yield the entry names of the directory *fd* holds, read through the handle.

    *fd* needs list access. A directory turned into a junction after it was opened
    lists its own (empty) entries, never the junction's target.

    :raises OSError: When the directory cannot be read.
    """
    buffer = ctypes.create_string_buffer(64 * 1024)
    info_class = _FILE_FULL_DIRECTORY_RESTART_INFO
    while _get_info(fd, info_class, buffer):
        info_class = _FILE_FULL_DIRECTORY_INFO
        raw = buffer.raw
        offset = 0
        while True:
            (next_offset,) = struct.unpack_from("<I", raw, offset)
            (length,) = struct.unpack_from("<I", raw, offset + _DIR_ENTRY_NAME_LENGTH)
            start = offset + _DIR_ENTRY_NAME
            name = raw[start : start + length].decode("utf-16-le", "surrogatepass")
            if name not in (".", ".."):
                yield name
            if not next_offset:
                break
            offset += next_offset
    error = ctypes.get_last_error()  # type: ignore[attr-defined]
    if error != _ERROR_NO_MORE_FILES:
        raise ctypes.WinError(error)  # type: ignore[attr-defined]


def is_plain_name(name: str) -> bool:
    """Return whether *name* is one entry name Windows path parsing would not rewrite.

    Win32 drops a trailing dot or space (``keep.txt.`` names ``keep.txt``,
    ``...`` names the parent), and a colon selects a stream or drive. Names over
    255 UTF-16 units are refused by :func:`open_beneath` instead.
    """
    return (
        name not in ("", ".", "..")
        and not name.endswith((".", " "))
        and not any(char in name for char in "\\/:\0")
    )


@contextlib.contextmanager
def hold_directories(
    base: Path, parts: Sequence[str], *, follow_base: bool, create: bool = False
) -> Iterator[int]:
    """Open *base* and each directory down *parts* below the previous one; yield the last fd.

    *base* is opened by path; every component below it is looked up in its parent's
    handle (:func:`open_beneath`), so no swap after a check can redirect the walk.
    The fds are closed when the context exits.

    :param base: Trusted starting directory, e.g. a resolved write grant.
    :param parts: Components from *base* down, e.g. ``("src", "pkg")``.
    :param follow_base: Whether *base* itself may be a link to a directory.
    :raises LinkComponentError: When a component is a link, junction or other reparse point.
    :raises NotADirectoryError: When a component is not a directory.
    :raises OSError: When a component is missing or cannot be opened.
    """
    access = FILE_TRAVERSE | FILE_READ_ATTRIBUTES
    with contextlib.ExitStack() as stack:
        fd = open_handle(base, access, follow=follow_base)
        stack.callback(os.close, fd)
        for depth, part in enumerate(("", *parts)):
            if depth:
                fd = (
                    open_beneath(fd, part, access, create_directory=True)
                    if create
                    else open_beneath(fd, part, access)
                )
                stack.callback(os.close, fd)
            info = os.fstat(fd)
            if is_reparse_stat(info):
                raise LinkComponentError(part or base.name)
            if not stat.S_ISDIR(info.st_mode):
                raise NotADirectoryError(
                    errno.ENOTDIR, os.strerror(errno.ENOTDIR), part or str(base)
                )
        yield fd


def open_resolved(
    path: Path,
    access: int = FILE_READ_ATTRIBUTES,
    *,
    write: bool = False,
    allow_link: bool = False,
) -> int:
    """Open a previously resolved name without following any new redirects."""
    path = path.absolute()
    with hold_directories(
        Path(path.anchor), path.parts[1:-1], follow_base=False, create=write
    ) as parent:
        if write:
            fd = open_beneath(
                parent, path.name, GENERIC_WRITE | FILE_READ_ATTRIBUTES, create_file=True
            )
        else:
            fd = open_beneath(parent, path.name, access)
        try:
            if not allow_link and is_reparse_stat(os.fstat(fd)):
                raise LinkComponentError(path.name)
            return fd
        except BaseException:
            os.close(fd)
            raise


def resolved_stat(path: Path, *, allow_link: bool = False) -> os.stat_result:
    fd = open_resolved(path, allow_link=allow_link)
    try:
        return os.fstat(fd)
    finally:
        os.close(fd)


def resolved_listdir(path: Path) -> list[str]:
    fd = open_resolved(path, FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES)
    try:
        return list_directory(fd)
    finally:
        os.close(fd)


def resolved_walk(start: str) -> Iterator[tuple[str, list[str], list[str]]]:
    """Top-down walk with mutable pruning, never entering a reparse point."""
    pending = [Path(start)]
    while pending:
        directory = pending.pop()
        try:
            names = resolved_listdir(directory)
        except OSError:
            continue
        directories, files = [], []
        for name in names:
            try:
                info = resolved_stat(directory / name, allow_link=True)
            except OSError:
                continue
            (
                directories if stat.S_ISDIR(info.st_mode) and not is_reparse_stat(info) else files
            ).append(name)
        yield str(directory), directories, files
        pending.extend(directory / name for name in reversed(directories))

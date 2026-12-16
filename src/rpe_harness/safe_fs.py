"""Cross-platform no-follow file/directory authority for assets and evolution.

POSIX uses retained directory descriptors (dir_fd/O_NOFOLLOW). Windows uses
handle-level validation: every traversed component is opened with
FILE_FLAG_OPEN_REPARSE_POINT, checked for FILE_ATTRIBUTE_REPARSE_POINT and
verified with GetFinalPathNameByHandleW. Directory handles are kept open with
delete/rename sharing denied so the verified chain cannot be renamed while the
token is in use. This is still a same-UID boundary with the same honest limits
as POSIX descriptor binding, not a kernel sandbox.
"""
from __future__ import annotations

import os
import stat
from contextlib import contextmanager
from pathlib import Path

_WINDOWS = os.name == 'nt'
_NOFOLLOW = getattr(os, 'O_NOFOLLOW', 0)
_DIRECTORY = getattr(os, 'O_DIRECTORY', 0)
_NONBLOCK = getattr(os, 'O_NONBLOCK', 0)
_REPARSE_ATTR = 0x400


def is_reparse_stat(info) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & _REPARSE_ATTR)


def _relative_parts(value) -> tuple[str, ...]:
    if (not isinstance(value, str) or not value or len(value) > 256 or '\\' in value
            or '\x00' in value or value.startswith('/')):
        raise ValueError('path must be a bounded relative path')
    parts = tuple(value.split('/'))
    if any(part in {'', '.', '..'} for part in parts):
        raise ValueError('path must not traverse directories')
    return parts


def _leaf(name) -> str:
    parts = _relative_parts(name)
    if len(parts) != 1:
        raise ValueError('expected a single path component')
    return parts[0]


if _WINDOWS:
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    _GENERIC_READ = 0x80000000
    _GENERIC_WRITE = 0x40000000
    _FILE_SHARE_READ = 1
    _FILE_SHARE_WRITE = 2
    _FILE_SHARE_DELETE = 4
    _CREATE_NEW = 1
    _OPEN_EXISTING = 3
    _OPEN_ALWAYS = 4
    _FILE_ATTRIBUTE_DIRECTORY = 0x10
    _FILE_ATTRIBUTE_REPARSE_POINT = 0x400
    _FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
    _FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
    _INVALID_HANDLE = ctypes.c_void_p(-1).value
    _FILE_ATTRIBUTE_TAG_INFO_CLASS = 9

    _k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                 wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                                 wintypes.HANDLE]
    _k32.CreateFileW.restype = wintypes.HANDLE
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CloseHandle.restype = wintypes.BOOL
    _k32.GetFinalPathNameByHandleW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR,
                                               wintypes.DWORD, wintypes.DWORD]
    _k32.GetFinalPathNameByHandleW.restype = wintypes.DWORD
    _k32.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                                  wintypes.LPVOID, wintypes.DWORD]
    _k32.GetFileInformationByHandleEx.restype = wintypes.BOOL

    class _AttributeTagInfo(ctypes.Structure):
        _fields_ = [('FileAttributes', wintypes.DWORD), ('ReparseTag', wintypes.DWORD)]

    def _raise_win_error(code=None):
        error = ctypes.get_last_error() if code is None else code
        if error in (2, 3):
            raise FileNotFoundError(error, ctypes.FormatError(error))
        if error in (80, 183):
            raise FileExistsError(error, ctypes.FormatError(error))
        raise OSError(error, ctypes.FormatError(error))

    def _final_path(handle) -> str:
        buffer = ctypes.create_unicode_buffer(32768)
        length = _k32.GetFinalPathNameByHandleW(handle, buffer, len(buffer), 0)
        if not length or length >= len(buffer):
            _raise_win_error()
        value = buffer.value
        if value.startswith('\\\\?\\UNC\\'):
            value = '\\\\' + value[8:]
        elif value.startswith('\\\\?\\'):
            value = value[4:]
        return os.path.normcase(os.path.abspath(value))

    def _attributes(handle) -> int:
        info = _AttributeTagInfo()
        if not _k32.GetFileInformationByHandleEx(
                handle, _FILE_ATTRIBUTE_TAG_INFO_CLASS, ctypes.byref(info), ctypes.sizeof(info)):
            _raise_win_error()
        return info.FileAttributes

    def _check_handle(handle, expected_path: Path, *, allow_reparse=False) -> int:
        expected = os.path.normcase(os.path.abspath(str(expected_path)))
        if _final_path(handle) != expected:
            raise ValueError('path resolved outside its bound directory')
        attrs = _attributes(handle)
        if not allow_reparse and attrs & _FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError('path must not contain symlinks or reparse points')
        return attrs

    def _open_handle(path: Path, access: int, disposition: int, *, flags: int,
                     share: int = _FILE_SHARE_READ | _FILE_SHARE_WRITE):
        handle = _k32.CreateFileW(str(path), access, share, None, disposition, flags, None)
        if handle in (0, None, _INVALID_HANDLE):
            _raise_win_error()
        return handle

    def _close_handle(handle) -> None:
        if handle not in (0, None, _INVALID_HANDLE):
            _k32.CloseHandle(handle)

    def _wrap_handle(handle, access: int) -> int:
        if access & _GENERIC_WRITE and access & _GENERIC_READ:
            flags = os.O_RDWR | os.O_BINARY
        elif access & _GENERIC_WRITE:
            flags = os.O_WRONLY | os.O_BINARY
        else:
            flags = os.O_RDONLY | os.O_BINARY
        try:
            return msvcrt.open_osfhandle(handle, flags)
        except OSError:
            _close_handle(handle)
            raise

    def _open_checked_file(path: Path, access: int, disposition: int, *,
                           allow_reparse=False, share=_FILE_SHARE_READ | _FILE_SHARE_WRITE):
        handle = _open_handle(path, access, disposition,
                              flags=_FILE_FLAG_OPEN_REPARSE_POINT, share=share)
        try:
            attrs = _check_handle(handle, path, allow_reparse=allow_reparse)
            fd = _wrap_handle(handle, access)
        except BaseException:
            _close_handle(handle)
            raise
        return fd, attrs

    def _open_dir_fd(path: Path) -> int:
        handle = _open_handle(
            path, _GENERIC_READ, _OPEN_EXISTING,
            flags=_FILE_FLAG_BACKUP_SEMANTICS | _FILE_FLAG_OPEN_REPARSE_POINT,
            share=_FILE_SHARE_READ | _FILE_SHARE_WRITE | _FILE_SHARE_DELETE)
        try:
            attrs = _check_handle(handle, path)
            if not attrs & _FILE_ATTRIBUTE_DIRECTORY:
                raise ValueError('path is not a directory')
            fd = _wrap_handle(handle, _GENERIC_READ)
        except BaseException:
            _close_handle(handle)
            raise
        return fd

    class _WindowsDirectory:
        _windows = True

        def __init__(self, path: Path, fds: list[int], paths: list[Path]):
            self.path = path
            self._fds = list(fds)
            self._paths = list(paths)
            self._closed = False

        @classmethod
        def open(cls, path, *, create=False):
            raw = Path(path)
            if not raw.is_absolute() or '..' in raw.parts:
                raise ValueError('directory path must be absolute without traversal')
            raw = Path(os.path.abspath(raw))
            fds: list[int] = []
            paths: list[Path] = []
            try:
                current = Path(raw.anchor)
                parts = raw.parts[1:]
                if not parts:
                    fds.append(_open_dir_fd(current))
                    paths.append(current)
                for part in parts:
                    current = current / part
                    try:
                        fd = _open_dir_fd(current)
                    except FileNotFoundError:
                        if not create:
                            raise
                        try:
                            os.mkdir(current, 0o700)
                        except FileExistsError:
                            pass
                        fd = _open_dir_fd(current)
                    fds.append(fd)
                    paths.append(current)
                return cls(raw, fds, paths)
            except BaseException:
                for fd in reversed(fds):
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                raise

        def _ensure_bound(self):
            if self._closed:
                raise ValueError('bound directory is closed')
            for fd, expected in zip(self._fds, self._paths):
                handle = msvcrt.get_osfhandle(fd)
                if _final_path(handle) != os.path.normcase(os.path.abspath(str(expected))):
                    raise ValueError('bound directory changed or was renamed')

        @property
        def fd(self):
            return self._fds[-1]

        @property
        def identity(self):
            info = os.fstat(self.fd)
            return info.st_dev, info.st_ino

        def close(self):
            if self._closed:
                return
            self._closed = True
            for fd in reversed(self._fds):
                try:
                    os.close(fd)
                except OSError:
                    pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.close()

        def child_path(self, relative) -> Path:
            self._ensure_bound()
            return self.path.joinpath(*_relative_parts(relative))

        @contextmanager
        def parent(self, relative, *, create=False):
            self._ensure_bound()
            parts = _relative_parts(relative)
            if len(parts) == 1:
                yield self, parts[0]
                return
            parent_path = self.path.joinpath(*parts[:-1])
            try:
                parent = type(self).open(parent_path, create=create)
            except OSError as error:
                raise ValueError('asset directory is missing, special, or contains a symlink') from error
            try:
                yield parent, parts[-1]
            finally:
                parent.close()

        def _open_leaf(self, name: str, limit: int) -> bytes:
            self._ensure_bound()
            full = self.path / name
            fd, attrs = _open_checked_file(full, _GENERIC_READ, _OPEN_EXISTING)
            if attrs & _FILE_ATTRIBUTE_DIRECTORY:
                os.close(fd)
                raise ValueError('asset file must be regular and within its size limit')
            try:
                metadata = os.fstat(fd)
                if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > limit:
                    raise ValueError('asset file must be regular and within its size limit')
                chunks, remaining = [], limit + 1
                while remaining:
                    chunk = os.read(fd, min(remaining, 65536))
                    if not chunk:
                        break
                    chunks.append(chunk)
                    remaining -= len(chunk)
                raw = b''.join(chunks)
                if len(raw) > limit:
                    raise ValueError('asset file exceeds its size limit')
                return raw
            finally:
                os.close(fd)

        def read(self, relative, limit, *, optional=False):
            try:
                with self.parent(relative) as (parent, name):
                    try:
                        return parent._open_leaf(name, limit)
                    except FileNotFoundError:
                        if optional:
                            return None
                        raise
            except OSError as error:
                raise ValueError('asset file is missing, special, or contains a symlink') from error

        def _lstat_leaf(self, name: str):
            self._ensure_bound()
            full = self.path / name
            handle = _open_handle(
                full, _GENERIC_READ, _OPEN_EXISTING,
                flags=_FILE_FLAG_OPEN_REPARSE_POINT | _FILE_FLAG_BACKUP_SEMANTICS,
                share=_FILE_SHARE_READ | _FILE_SHARE_WRITE)
            try:
                attrs = _check_handle(handle, full, allow_reparse=True)
                if attrs & _FILE_ATTRIBUTE_REPARSE_POINT:
                    info = os.lstat(full)
                    _close_handle(handle)
                    return info
                fd = _wrap_handle(handle, _GENERIC_READ)
            except BaseException:
                _close_handle(handle)
                raise
            try:
                return os.fstat(fd)
            finally:
                os.close(fd)

        def stat(self, relative):
            with self.parent(relative) as (parent, name):
                try:
                    return parent._lstat_leaf(name)
                except FileNotFoundError:
                    raise
                except ValueError:
                    raise
                except OSError as error:
                    raise ValueError('asset file is missing, special, or contains a symlink') from error

        def stat_checked(self, relative):
            info = self.stat(relative)
            if is_reparse_stat(info):
                raise ValueError('path must not contain symlinks or reparse points')
            return info

        def open_dir(self, relative, *, create=False):
            self._ensure_bound()
            parts = _relative_parts(relative)
            target = self.path.joinpath(*parts)
            try:
                return type(self).open(target, create=create)
            except FileNotFoundError:
                raise
            except OSError as error:
                raise ValueError('asset directory is missing, special, or contains a symlink') from error

        def mkdir(self, name, mode=0o700):
            self._ensure_bound()
            name = _leaf(name)
            return os.mkdir(self.path / name, mode)

        def rmdir(self, name, *, expected_identity=None):
            self._ensure_bound()
            name = _leaf(name)
            if expected_identity is not None:
                info = self.stat_checked(name)
                if not stat.S_ISDIR(info.st_mode) or (info.st_dev, info.st_ino) != expected_identity:
                    raise ValueError('owned stage was replaced; refusing cleanup')
            os.rmdir(self.path / name)

        def unlink(self, name):
            self._ensure_bound()
            name = _leaf(name)
            full = self.path / name
            try:
                os.unlink(full)
            except PermissionError:
                if is_reparse_stat(os.lstat(full)):
                    os.rmdir(full)
                else:
                    raise

        def list_names(self):
            self._ensure_bound()
            with os.scandir(self.path) as entries:
                return [entry.name for entry in entries]

        def write_new(self, name, data, mode=0o400):
            self._ensure_bound()
            name = _leaf(name)
            full = self.path / name
            fd, attrs = _open_checked_file(
                full, _GENERIC_WRITE, _CREATE_NEW, share=_FILE_SHARE_READ)
            if attrs & _FILE_ATTRIBUTE_DIRECTORY:
                os.close(fd)
                raise ValueError('asset file must be regular')
            try:
                with os.fdopen(fd, 'wb') as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
            except BaseException:
                try:
                    os.unlink(full)
                except OSError:
                    pass
                raise

        def hardlink(self, source_name, dest_dir, dest_name):
            self._ensure_bound()
            dest_dir._ensure_bound()
            source_name, dest_name = _leaf(source_name), _leaf(dest_name)
            source_info = self.stat_checked(source_name)
            if not stat.S_ISREG(source_info.st_mode):
                raise ValueError('hardlink source must be a regular file')
            try:
                dest_dir.stat(dest_name)
            except FileNotFoundError:
                pass
            else:
                raise FileExistsError('destination already exists')
            source, destination = self.path / source_name, dest_dir.path / dest_name
            os.link(source, destination)
            linked = dest_dir.stat_checked(dest_name)
            if (linked.st_dev, linked.st_ino) != (source_info.st_dev, source_info.st_ino):
                raise ValueError('hardlink identity changed')

        def open_stream(self, name, *, create=False, exclusive=False, mode=0o600):
            self._ensure_bound()
            name = _leaf(name)
            full = self.path / name
            disposition = _CREATE_NEW if exclusive else (_OPEN_ALWAYS if create else _OPEN_EXISTING)
            fd, attrs = _open_checked_file(
                full, _GENERIC_READ | _GENERIC_WRITE, disposition)
            if attrs & _FILE_ATTRIBUTE_DIRECTORY:
                os.close(fd)
                raise ValueError('maintenance lease must be a regular file')
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise ValueError('maintenance lease must be a regular file')
                return os.fdopen(fd, 'a+b')
            except BaseException:
                os.close(fd)
                raise

        def fsync(self):
            return None

else:
    class _PosixDirectory:
        _windows = False

        def __init__(self, fd: int, path: Path):
            self._fd = fd
            self.path = path
            self._closed = False

        @classmethod
        def open(cls, path, *, create=False):
            raw = Path(path)
            if not raw.is_absolute() or '..' in raw.parts:
                raise ValueError('directory path must be absolute without traversal')
            raw = Path(os.path.abspath(raw))
            fd = os.open('/', os.O_RDONLY | _DIRECTORY)
            try:
                for part in raw.parts[1:]:
                    if create:
                        try:
                            os.mkdir(part, 0o700, dir_fd=fd)
                        except FileExistsError:
                            pass
                    child = os.open(part, os.O_RDONLY | _DIRECTORY | _NOFOLLOW, dir_fd=fd)
                    os.close(fd)
                    fd = child
                return cls(fd, raw)
            except BaseException as error:
                try:
                    os.close(fd)
                except OSError:
                    pass
                if isinstance(error, OSError):
                    raise ValueError('asset directory is missing, special, or contains a symlink') from error
                raise

        @property
        def fd(self):
            return self._fd

        @property
        def identity(self):
            info = os.fstat(self._fd)
            return info.st_dev, info.st_ino

        def close(self):
            if self._closed:
                return
            self._closed = True
            try:
                os.close(self._fd)
            except OSError:
                pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.close()

        def child_path(self, relative) -> Path:
            return self.path.joinpath(*_relative_parts(relative))

        @contextmanager
        def parent(self, relative, *, create=False):
            parts = _relative_parts(relative)
            fd = os.dup(self._fd)
            try:
                for part in parts[:-1]:
                    if create:
                        try:
                            os.mkdir(part, 0o700, dir_fd=fd)
                        except FileExistsError:
                            pass
                    child = os.open(part, os.O_RDONLY | _DIRECTORY | _NOFOLLOW, dir_fd=fd)
                    os.close(fd)
                    fd = child
                parent = type(self)(fd, self.path.joinpath(*parts[:-1]))
                fd = None
                try:
                    yield parent, parts[-1]
                finally:
                    parent.close()
            except BaseException:
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                raise

        def _open_leaf(self, name: str, limit: int) -> bytes:
            fd = os.open(name, os.O_RDONLY | _NOFOLLOW | _NONBLOCK, dir_fd=self._fd)
            try:
                metadata = os.fstat(fd)
                if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > limit:
                    raise ValueError('asset file must be regular and within its size limit')
                chunks, remaining = [], limit + 1
                while remaining:
                    chunk = os.read(fd, min(remaining, 65536))
                    if not chunk:
                        break
                    chunks.append(chunk)
                    remaining -= len(chunk)
                raw = b''.join(chunks)
                if len(raw) > limit:
                    raise ValueError('asset file exceeds its size limit')
                return raw
            finally:
                os.close(fd)

        def read(self, relative, limit, *, optional=False):
            try:
                with self.parent(relative) as (parent, name):
                    try:
                        return parent._open_leaf(name, limit)
                    except FileNotFoundError:
                        if optional:
                            return None
                        raise
            except OSError as error:
                raise ValueError('asset file is missing, special, or contains a symlink') from error

        def stat(self, relative):
            with self.parent(relative) as (parent, name):
                return os.stat(name, dir_fd=parent._fd, follow_symlinks=False)

        def stat_checked(self, relative):
            info = self.stat(relative)
            if is_reparse_stat(info):
                raise ValueError('path must not contain symlinks or reparse points')
            return info

        def open_dir(self, relative, *, create=False):
            parts = _relative_parts(relative)
            fd = os.dup(self._fd)
            try:
                for part in parts:
                    if create:
                        try:
                            os.mkdir(part, 0o700, dir_fd=fd)
                        except FileExistsError:
                            pass
                    child = os.open(part, os.O_RDONLY | _DIRECTORY | _NOFOLLOW, dir_fd=fd)
                    os.close(fd)
                    fd = child
                child_dir = type(self)(fd, self.path.joinpath(*parts))
                fd = None
                return child_dir
            except OSError as error:
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                if isinstance(error, FileNotFoundError):
                    raise
                raise ValueError('asset directory is missing, special, or contains a symlink') from error
            finally:
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass

        def mkdir(self, name, mode=0o700):
            name = _leaf(name)
            return os.mkdir(name, mode, dir_fd=self._fd)

        def rmdir(self, name, *, expected_identity=None):
            name = _leaf(name)
            if expected_identity is not None:
                info = self.stat_checked(name)
                if not stat.S_ISDIR(info.st_mode) or (info.st_dev, info.st_ino) != expected_identity:
                    raise ValueError('owned stage was replaced; refusing cleanup')
            os.rmdir(name, dir_fd=self._fd)

        def unlink(self, name):
            name = _leaf(name)
            os.unlink(name, dir_fd=self._fd)

        def list_names(self):
            with os.scandir(self._fd) as entries:
                return [entry.name for entry in entries]

        def write_new(self, name, data, mode=0o400):
            name = _leaf(name)
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW,
                         mode, dir_fd=self._fd)
            try:
                with os.fdopen(fd, 'wb') as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
            except BaseException:
                try:
                    os.unlink(name, dir_fd=self._fd)
                except OSError:
                    pass
                raise

        def hardlink(self, source_name, dest_dir, dest_name):
            source_name, dest_name = _leaf(source_name), _leaf(dest_name)
            info = self.stat_checked(source_name)
            if not stat.S_ISREG(info.st_mode):
                raise ValueError('hardlink source must be a regular file')
            os.link(source_name, dest_name, src_dir_fd=self._fd,
                    dst_dir_fd=dest_dir._fd, follow_symlinks=False)

        def open_stream(self, name, *, create=False, exclusive=False, mode=0o600):
            name = _leaf(name)
            flags = os.O_RDWR | _NOFOLLOW | _NONBLOCK
            if exclusive:
                flags |= os.O_CREAT | os.O_EXCL
            elif create:
                flags |= os.O_CREAT
            fd = os.open(name, flags, mode, dir_fd=self._fd)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise ValueError('maintenance lease must be a regular file')
                return os.fdopen(fd, 'a+b')
            except BaseException:
                os.close(fd)
                raise

        def fsync(self):
            os.fsync(self._fd)


Directory = _WindowsDirectory if _WINDOWS else _PosixDirectory


def read_regular_file_secure(path, max_bytes):
    """Read a regular file after validating every component at handle/descriptor level."""
    target = Path(path)
    if not target.is_absolute():
        raise ValueError('path must be absolute')
    parent = Directory.open(target.parent)
    try:
        return parent._open_leaf(target.name, max_bytes if max_bytes is not None else 1 << 63)
    finally:
        parent.close()


def directory_identity_no_links(path):
    """Validate an absolute directory chain and return (st_dev, st_ino)."""
    with Directory.open(path) as directory:
        return directory.identity


def is_link_or_reparse(path):
    """True for a symlink/reparse leaf or, on Windows, any reparse component."""
    if os.name == 'nt':
        return path_has_reparse_or_symlink(path)
    try:
        return is_reparse_stat(os.lstat(path))
    except OSError:
        return False


def path_has_reparse_or_symlink(path):
    """True if any existing component is a symlink/junction/reparse point."""
    target = Path(os.path.abspath(Path(path).expanduser()))
    cursor = Path(target.anchor)
    for part in target.parts[1:]:
        cursor /= part
        try:
            if is_reparse_stat(os.lstat(cursor)):
                return True
        except FileNotFoundError:
            return False
    return False


def require_regular_file_no_links(path, message):
    target = Path(os.path.abspath(Path(path).expanduser()))
    if path_has_reparse_or_symlink(target):
        raise ValueError(message)
    try:
        info = os.lstat(target)
    except OSError as error:
        raise ValueError(message) from error
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(message)
    return target

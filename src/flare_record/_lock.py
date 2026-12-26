"""
One writer at a time for a flare database file, across processes.

build_database(), download_database() and update_database() each hold this lock while they work
on a database file. Without it, an update that opened the file before a build or download moved
a new one into place would commit its rows to the old, already replaced file and still report
success. With it, whichever comes second waits for the first to finish, up to LOCK_TIMEOUT
seconds, and then gives up without changing anything.

The lock is an operating-system lock on an empty file beside the database (flares.db.lock):
flock() on POSIX, msvcrt.locking() on Windows. The operating system releases it when the process
ends, however it ends, so a crash or a killed process never leaves a stale lock behind. The file
itself stays: deleting a lock file while another process may be opening it would let two
processes hold "the" lock at once. Readers (getData(), get_database_info()) don't take it for
ordinary queries; they take it only for the two writes a query can make (see db.py), and never wait.

Advisory only: it coordinates flare_record's own writers, not other programs. Locks on network
file systems (NFS, SMB) depend on the server and may not be enforced.
"""

import errno
import os
import time
from contextlib import contextmanager
from pathlib import Path

LOCK_SUFFIX = ".lock"
# how long a writer waits for another one to finish before giving up; an update can take minutes,
# so this only rides out short overlaps instead of queueing behind a long-running operation
LOCK_TIMEOUT = 30.0
_POLL_INTERVAL = 0.1

if os.name == "nt":
    import msvcrt

    def _try_lock(fd):
        os.lseek(fd, 0, os.SEEK_SET)   # msvcrt.locking() locks from the current position
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)   # byte 0; Windows allows locking past the end of a file
            return True
        except OSError as e:
            if e.errno in (errno.EACCES, errno.EDEADLOCK):
                return False
            raise

    def _unlock(fd):
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _try_lock(fd):
        # flock(), not lockf(): its lock belongs to this open file, so a second open in the same process
        # (another thread) also has to wait, and closing some other descriptor never drops it
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError as e:
            if e.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                return False
            raise

    def _unlock(fd):
        fcntl.flock(fd, fcntl.LOCK_UN)


def lock_path(database):
    """The lock file for a database path; a symlink and the file it points to share one."""
    return Path(os.path.realpath(database) + LOCK_SUFFIX)


def _locked(fd, path, error, unchanged):
    try:
        return _try_lock(fd)
    except OSError as e:   # e.g. a file system that has no locks at all
        raise error(f"Can't lock {path} ({e}). {unchanged}") from e


@contextmanager
def write_lock(database, error, unchanged, create_folder=True, timeout=None):
    """Holds the write lock for database for the duration of the with block.

    error: the exception class to raise when the lock can't be had; unchanged: the sentence that
    tells the user nothing was changed. Waits at most timeout seconds (default LOCK_TIMEOUT) for
    another writer; 0 tries once.
    A missing folder is created when create_folder is true (build and download create it anyway);
    otherwise there is no database there to protect, and the block runs without the lock.
    """
    path = lock_path(database)
    if not create_folder and not path.parent.is_dir():
        yield
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
    except OSError as e:
        raise error(f"Can't create the lock file {path} ({e}). {unchanged}") from e
    try:
        wait = LOCK_TIMEOUT if timeout is None else timeout
        deadline = time.monotonic() + wait
        while not _locked(fd, path, error, unchanged):
            if time.monotonic() >= deadline:
                raise error(
                    f"Another flare_record operation (a build, download or update) is writing to "
                    f"{database}; waited {wait:g} s for it to finish. Try again once it has. "
                    f"{unchanged}")
            time.sleep(_POLL_INTERVAL)
        try:
            yield
        finally:
            try:
                _unlock(fd)
            except OSError:
                pass   # closing the file below releases it anyway
    finally:
        os.close(fd)

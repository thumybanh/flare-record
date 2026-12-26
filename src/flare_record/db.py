"""
db.py — finds the local database and checks it's actually usable before
any query touches it.
 
Design choice: the database is a single SQLite file, not the raw
events.json/noaa_data files. SQLite lets getData() filter with an
indexed where clause instead of scanning every record in Python on
every call, and it's one file, which makes "download the db" a
single-file operation.
"""

import os 
import secrets
import shutil
import sqlite3
from pathlib import Path


from ._lock import write_lock
from .exceptions import FlareDatabaseError, FlareDatabaseInvalidError, FlareDatabaseNotFoundError

DEFAULT_DB_PATH = Path.home() / ".flare_record" / "flares.db"
# a snapshot of the database that ships inside the package, so there is something to query and update at once
BUNDLED_DB_PATH = Path(__file__).parent / "data" / "flares.db"
REQUIRED_COLUMNS = {"source", "begin_time", "peak_time", "end_time",
                    "goes_class", "goes_family", "goes_magnitude", "active_region"}
# sources renamed since earlier builds: old name -> the name used now. The old one is still accepted everywhere.
RENAMED_SOURCES = {"LMSAL": "SSW"}

def canonical_source(name):
    """'ssw' -> 'SSW', and the old name 'lmsal' -> 'SSW'."""
    name = name.strip().upper()
    return RENAMED_SOURCES.get(name, name)

def get_db_path(): 
    override = os.environ.get("FLARE_RECORD_DB")
    return Path(override).expanduser() if override else DEFAULT_DB_PATH

def install_bundled_database(path):
    """First use: copies the database that ships with the package to the default location.

    Does nothing when the user already has a database there (an upgrade never overwrites it, so
    their updates are kept) or points FLARE_RECORD_DB somewhere else. It is a copy, not a link,
    because the install folder is often read-only and updates go into the user's own file."""
    if path != DEFAULT_DB_PATH or path.exists() or not BUNDLED_DB_PATH.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    print(f"Copying the database that ships with flare_record to {path} (update it with flare-record-update)")
    # a half-copied file must never look like a database; a unique name, so two processes copying at once
    # (say, parallel jobs on a fresh install) never write into the same file
    part = path.with_name(f".{path.name}.{secrets.token_hex(8)}.part")
    try:
        shutil.copyfile(BUNDLED_DB_PATH, part)
        try:
            # unlike os.replace, os.link never overwrites: a database another process built, downloaded or
            # copied there meanwhile is kept
            os.link(part, path)
        except FileExistsError:
            pass
        except (OSError, AttributeError):   # a file system (or platform) without hard links
            _replace_if_absent(part, path)
    finally:
        try:
            os.remove(part)
        except OSError:
            pass   # already moved into place

def _replace_if_absent(part, path):
    # Without os.link, "move it into place unless something is there" takes two steps; the write lock
    # keeps builds, downloads, updates and other first uses from slipping in between them.
    with write_lock(path, FlareDatabaseError,
                    f"The shipped database was not copied to {path}; nothing there was changed."):
        if not path.exists():
            os.replace(part, path)

def validate_database(path):
    if not path.exists(): 
        raise FlareDatabaseNotFoundError(path)
    if not path.is_file():
        raise FlareDatabaseInvalidError(path, "it is a directory, not a database file")
    if path.stat().st_size == 0:
        raise FlareDatabaseInvalidError(path, "the file is empty (0 bytes), possibly an interrupted build or download")
    
    conn = None
    try: 
        conn = sqlite3.connect(str(path))
        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='flares'"
        )
        if cursor.fetchone() is None: 
            raise FlareDatabaseInvalidError(path, "missing the 'flares' table")
        
        cursor = conn.execute("PRAGMA table_info(flares)")
        actual_columns = {row[1] for row in cursor.fetchall()}
        missing = REQUIRED_COLUMNS - actual_columns
        if missing: 
            raise FlareDatabaseInvalidError(path, f"missing columns: {sorted(missing)}")
        row_count = conn.execute("SELECT COUNT(*) FROM flares").fetchone()[0]
        if row_count == 0:
            raise FlareDatabaseInvalidError(path, "the flares table is empty")
        
    except sqlite3.DatabaseError as e:
        # This is what a corrupted file raises, e.g. a partial download, or a non-database file that happens to sit at this path.
        raise FlareDatabaseInvalidError(path, f"not a valid SQLite file ({e})")
    finally:
        if conn is not None:
            conn.close()

def migrate_source_names(path):
    """Renames rows stored under an old source name (LMSAL, now SSW) by an earlier version.

    All in one transaction, so it happens completely or not at all, and running it again does
    nothing. A database holding both names must not end up with a record twice: an old-name row
    that equals a new-name row in every column is dropped instead of renamed. The two may also
    differ only because one has no position (older databases didn't store it); then one row stays,
    with the position. Rows that differ in anything else are separate records and are all kept.
    Each new-name row absorbs at most one old one, so repeats within one name are left as they are.

    Returns (rows renamed, old rows that were already there under the new name).
    """
    conn = sqlite3.connect(str(path), timeout=30, isolation_level=None)   # transactions are explicit here
    try:
        stored = [old for old in RENAMED_SOURCES
                  if conn.execute("SELECT 1 FROM flares WHERE source = ? LIMIT 1", (old,)).fetchone()]
        if not stored:
            return 0, 0
        conn.execute("BEGIN IMMEDIATE")   # one writer at a time; whoever comes second finds nothing to do
        try:
            has_position = "position" in {row[1] for row in conn.execute("PRAGMA table_info(flares)")}
            renamed = absorbed = 0
            for old in stored:
                new = RENAMED_SOURCES[old]
                absorbed += _absorb_twins(conn, old, new, has_position)
                renamed += conn.execute("UPDATE flares SET source = ? WHERE source = ?", (new, old)).rowcount
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()
    if renamed or absorbed:
        extra = f"; {absorbed} were already there as SSW and were not duplicated" if absorbed else ""
        print(f"Renamed {renamed} LMSAL flares to SSW in {path}{extra}")
    return renamed, absorbed

def _absorb_twins(conn, old, new, has_position):
    """Deletes each old-name row that is already stored under the new name; returns how many."""
    query = ("SELECT rowid, " + ("position" if has_position else "NULL") + ", begin_time, peak_time, end_time, "
             "goes_class, goes_family, goes_magnitude, active_region FROM flares WHERE source = ? ORDER BY rowid")
    free = {}   # the other columns -> the new-name rows not yet paired, as [rowid, position]
    for rowid, position, *record in conn.execute(query, (new,)):
        free.setdefault(tuple(record), []).append([rowid, position])
    if not free:
        return 0

    waiting = [(rowid, position, tuple(record)) for rowid, position, *record in conn.execute(query, (old,))]
    absorbed = 0
    # exact twins first, so a row without a position can't take the partner of one that matches exactly
    for same in (lambda a, b: a == b, lambda a, b: a is None or b is None):
        left = []
        for rowid, position, record in waiting:
            twins = free.get(record, [])
            twin = next((t for t in twins if same(position, t[1])), None)
            if twin is None:
                left.append((rowid, position, record))
                continue
            twins.remove(twin)
            if has_position and twin[1] is None and position is not None:
                conn.execute("UPDATE flares SET position = ? WHERE rowid = ?", (position, twin[0]))
            conn.execute("DELETE FROM flares WHERE rowid = ?", (rowid,))
            absorbed += 1
        waiting = left
    return absorbed

def connect():
    path = get_db_path()
    install_bundled_database(path)
    validate_database(path)
    if _has_old_names(path):   # an ordinary query writes nothing and takes no lock
        try:
            # never while a build, download or update is writing to the file, and never waiting for one
            with write_lock(path, FlareDatabaseError, "", timeout=0):
                migrate_source_names(path)
        except (sqlite3.OperationalError, FlareDatabaseError):
            pass   # read-only, busy or locked: left as it is. getData reads the old name as SSW, and converts it when it can
    return sqlite3.connect(str(path))

def _has_old_names(path):
    conn = sqlite3.connect(str(path))
    try:
        return any(conn.execute("SELECT 1 FROM flares WHERE source = ? LIMIT 1", (old,)).fetchone()
                   for old in RENAMED_SOURCES)
    except sqlite3.DatabaseError:
        return False
    finally:
        conn.close()
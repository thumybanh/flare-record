"""
setup.py — builds flares.db from your SSW and NOAA source files.
 
This is the "download the db" step, adapted to what actually exists
right now: the raw data lives in your solar-events-dashboard repo
(events.json + noaa_data/). build_database() turns those into the single SQLite file getData() reads from.
 
download_database() is the function a user would call to just fetches a file to the right local path,
so no one needs the raw repo to use the package.
"""

import csv
import json
import os
import re
import secrets
import shutil
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from ._lock import write_lock
from .db import DEFAULT_DB_PATH, get_db_path, validate_database
from .dedupe import merge_duplicates, position_without_ar
from .exceptions import FlareDatabaseBuildError, FlareDatabaseDownloadError, FlareDatabaseInvalidError
from . import metadata

# Older NOAA reports write classes as "X1", "C1.23", "C6,2" or a bare "C"; newer ones and SSW use "X1.0".
CLASS_RE = re.compile(r"([ABCMX])(\d+(?:[.,]\d+)?)?")

def _parse_class(text):
    # Returns (normalized class, magnitude) so "X1" and "X1.0" are stored the same way, or None if text isn't a GOES class.
    match = CLASS_RE.fullmatch(text.strip().upper())
    if not match:
        return None
    letter, number = match.groups()
    if number is None:
        return letter, None
    magnitude = float(number.replace(",", "."))
    decimals = len(number.replace(",", ".").partition(".")[2])
    return f"{letter}{magnitude:.{max(decimals, 1)}f}", magnitude

def _clean_hhmm(text):
    # NOAA prefixes uncertain times with a letter (B = before, A = after, U = uncertain); keep the time, drop the letter.
    match = re.fullmatch(r"[A-Z]?(\d{4})", text)
    if match and int(match.group(1)[:2]) < 24 and int(match.group(1)[2:]) < 60:
        return match.group(1)
    return None

def _combine(day, hhmm): 
    return day + timedelta(hours=int(hhmm[:2]), minutes=int(hhmm[2:]))

def _load_noaa_flares(noaa_dir): 
    flares=[]
    for filename in sorted(os.listdir(noaa_dir)): 
        if not re.fullmatch(r"\d{8}events\.txt", filename): # skip the files that doesnt follow the date format
            continue 
        file_date = datetime.strptime(filename[:8],"%Y%m%d")
        with open(os.path.join(noaa_dir,filename), errors="ignore") as f:
            for line in f:
                if line.startswith((":", "#")) or " XRA " not in line: 
                    continue
                columns = line.replace("+", " ").split()
                xra_position = columns.index("XRA")
                begin_hhmm, peak_hhmm, end_hhmm = (_clean_hhmm(c) for c in columns[1:4])
                parsed_class = _parse_class(columns[xra_position+2]) if len(columns) > xra_position + 2 else None
                region_field = columns[xra_position + 4] if len(columns) > xra_position + 4 else ""
                if not (begin_hhmm and parsed_class):
                    continue
                goes_class, goes_magnitude = parsed_class
                begin_dt = _combine(file_date, begin_hhmm)
                peak_dt = _combine(file_date, peak_hhmm) if peak_hhmm else None
                end_dt = _combine(file_date, end_hhmm) if end_hhmm else None
                if peak_dt and peak_dt < begin_dt:
                    peak_dt += timedelta(days=1)
                if end_dt and end_dt < begin_dt:
                    end_dt += timedelta(days=1)
                active_region = int(region_field) % 10000 if region_field.isdigit() else None
                flares.append({
                    "source": "NOAA", "begin_time": begin_dt.isoformat(),
                    "peak_time": peak_dt.isoformat() if peak_dt else None,
                    "end_time": end_dt.isoformat() if end_dt else None,
                    "goes_class": goes_class, "goes_magnitude": goes_magnitude,
                    "active_region": active_region,
                })
    return flares

def _time_after(begin_dt, hms_string):
    try:
        t = datetime.strptime(hms_string, "%H:%M:%S")
    except (ValueError, TypeError):
        return None
    combined = begin_dt.replace(hour=t.hour, minute=t.minute, second=0)
    return combined + timedelta(days=1) if combined < begin_dt else combined
 

def _load_ssw_events(events_json_path):
    # an events.json that still lists one flare twice (SSW's duplicates) is merged first; one that is already merged is unchanged
    with open(events_json_path) as f:
        raw_events = json.load(f)
    # a file that is valid JSON but not a list of event objects is the wrong file, not a list with no flares in it
    if not isinstance(raw_events, list) or not all(isinstance(ev, dict) for ev in raw_events):
        raise ValueError("expected a JSON list of SSW event objects")
    return _ssw_rows(merge_duplicates(raw_events))

def _ssw_rows(raw_events):
    # raw_events: dicts shaped like SSW's events.json entries (also what update_database() scrapes)
    events = []
    for ev in raw_events:
        parsed_class = _parse_class(ev.get("event_GOES") or "")
        if not parsed_class:
            continue
        goes_class, goes_magnitude = parsed_class
        try:
            begin_dt = datetime.strptime(ev["event_start"], "%Y/%m/%d %H:%M:%S")
        except (KeyError, ValueError, TypeError):
            continue
        peak_dt = _time_after(begin_dt, ev.get("event_peak"))
        end_dt = _time_after(begin_dt, ev.get("event_stop"))
        region_match = re.search(r"\(\s*(\d+)\s*\)", ev.get("event_position") or "")
        active_region = int(region_match.group(1)) % 10000 if region_match else None
        events.append({
            "source": "SSW", "begin_time": begin_dt.isoformat(),
            "peak_time": peak_dt.isoformat() if peak_dt else None,
            "end_time": end_dt.isoformat() if end_dt else None,
            "goes_class": goes_class, "goes_magnitude": goes_magnitude,
            "active_region": active_region,
            # SSW's derived position without the "( AR )" part; what tells two same-class, same-peak flares apart
            "position": position_without_ar(ev.get("event_position")) or None,
        })
    return events

def _load_ncei_flares(csv_path):
    # NCEI's science-quality GOES flare report: one CSV row per flare.
    flares = []
    with open(csv_path, newline="") as f:
        for row in csv.DictReader(f):
            parsed_class = _parse_class(row.get("flare_class") or "")
            try:
                begin_dt = datetime.fromisoformat((row.get("start_time") or "").strip())
            except ValueError:
                continue
            if not parsed_class:
                continue
            goes_class, goes_magnitude = parsed_class
            peak_dt = _iso_or_none(row.get("time"))
            end_dt = _iso_or_none(row.get("end_time"))
            region = (row.get("active_region") or "").strip()
            flares.append({
                "source": "NCEI", "begin_time": begin_dt.isoformat(),
                "peak_time": peak_dt, "end_time": end_dt,
                "goes_class": goes_class, "goes_magnitude": goes_magnitude,
                "active_region": int(region) % 10000 if region.isdigit() and int(region) % 10000 else None,
            })
    return flares

def _iso_or_none(text):
    try:
        return datetime.fromisoformat((text or "").strip()).isoformat()
    except ValueError:
        return None


# ---- replacing a database safely ------------------------------------------------------------
#
# build_database() and download_database() never write into the destination file. They write a new
# database to a uniquely named temporary file in the same folder, check it, close it, and only then
# move it over the destination with os.replace(), which is atomic when both are in one folder: a reader
# sees either the old file or the new one, never a mix. Any failure before that move deletes the
# temporary file and leaves the destination exactly as it was (or absent, if there was none).

SQLITE_HEADER = b"SQLite format 3\x00"
# files SQLite keeps beside a database while a program has it open, or after one stopped mid-write
SQLITE_SIDECARS = ("-journal", "-wal", "-shm")
# the columns _load_ncei_flares() cannot keep a row without; the others are read when present
NCEI_REQUIRED_COLUMNS = ("start_time", "flare_class")


class _MissingInputError(FlareDatabaseBuildError, FileNotFoundError):
    """A required input path does not exist. Also a FileNotFoundError, which is what this raised before."""


def _unchanged(requested):
    if os.path.lexists(requested):
        return f"The existing database at {requested} was not changed."
    return f"Nothing was written to {requested}."


def _replace_target(requested, error):
    """The file that will be replaced: for a symlink, the file it points to, so the link stays a link."""
    target = Path(os.path.realpath(requested)) if requested.is_symlink() else requested
    if target.is_dir():
        raise error(f"{requested} is a folder; output_path must be the path of a database file.")
    return target


def _check_replaceable(target, requested, error):
    # A -journal, -wal or -shm file beside the database means a program has it open, or one stopped while
    # writing to it. SQLite finds those files by name, so swapping the main file under them could make it
    # apply stale pages to the new database. Nothing is replaced while one exists.
    for suffix in SQLITE_SIDECARS:
        sidecar = Path(str(target) + suffix)
        if os.path.lexists(sidecar):
            raise error(
                f"{sidecar} exists: a program may be using the database at {requested}, or one stopped "
                f"while writing to it. Close every program using it and try again, or write to a "
                f"different output_path. {_unchanged(requested)}")


def _new_temp(target, requested, error):
    """Creates an empty, uniquely named file beside target (the same folder, so os.replace stays atomic)."""
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        while True:
            temp = target.with_name(f".{target.name}.{secrets.token_hex(8)}.tmp")
            try:
                # 0o666 less the umask: the permissions any new file gets (tempfile.mkstemp would force 0o600)
                os.close(os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666))
                return temp
            except FileExistsError:
                continue
    except OSError as e:
        raise error(f"Can't create a temporary file in {target.parent} ({e}). {_unchanged(requested)}") from e


def _remove_temp(temp):
    for path in [str(temp)] + [str(temp) + suffix for suffix in SQLITE_SIDECARS]:
        try:
            os.remove(path)
        except OSError:
            pass   # already gone, or can't be removed: a leftover .tmp file is never read as a database


def _describe_non_sqlite(head):
    text = head.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if text.startswith(b"<"):
        kind = "an HTML or XML page"
    elif text.startswith((b"{", b"[")):
        kind = "JSON"
    else:
        kind = f"data starting with {head[:16]!r}"
    return f"it is {kind}, not a SQLite database (an error page, or the wrong URL?)"


def _check_candidate(path):
    """Checks a new database file before it may replace anything; returns how many flares it holds.

    Raises FlareDatabaseInvalidError with the reason. It makes the checks getData() makes on every
    connection (db.validate_database: a 'flares' table with the required columns and at least one row)
    plus SQLite's own consistency check. A database from an earlier version, without the metadata table
    or the position column, passes. Only the candidate file is opened: no first-use copy, no migration.
    """
    path = Path(path)
    size = path.stat().st_size
    with open(path, "rb") as f:
        head = f.read(100)
    if size == 0:
        raise FlareDatabaseInvalidError(path, "the file is empty (0 bytes)")
    if not head.startswith(SQLITE_HEADER):
        raise FlareDatabaseInvalidError(path, _describe_non_sqlite(head))
    if len(head) < 100:
        raise FlareDatabaseInvalidError(path, f"the file is truncated ({size} bytes, shorter than a SQLite header)")
    page_size = int.from_bytes(head[16:18], "big")
    page_size = 65536 if page_size == 1 else page_size
    pages = int.from_bytes(head[28:32], "big")
    # the header's page count is only meaningful when its "version-valid-for" field matches the change counter
    if head[24:28] == head[92:96] and pages and size < pages * page_size:
        raise FlareDatabaseInvalidError(path, f"the file is truncated ({size} of {pages * page_size} bytes)")
    validate_database(path)
    conn = sqlite3.connect(str(path))
    try:
        problems = [row[0] for row in conn.execute("PRAGMA integrity_check(5)")]
        count = conn.execute("SELECT COUNT(*) FROM flares").fetchone()[0]
    except sqlite3.DatabaseError as e:
        raise FlareDatabaseInvalidError(path, f"not a valid SQLite file ({e})") from e
    finally:
        conn.close()
    if problems != ["ok"]:
        raise FlareDatabaseInvalidError(path, "SQLite's integrity check failed: " + "; ".join(problems))
    return count


def _sync_folder(folder):
    # makes the rename itself durable on POSIX; Windows has no fsync for folders
    if os.name != "posix":
        return
    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _install(temp, target, requested, error):
    """Moves a checked, closed temp database over target in one atomic step."""
    _check_replaceable(target, requested, error)   # again: a program may have opened it meanwhile
    if target.exists():
        try:
            shutil.copymode(target, temp)   # keep the permissions the user gave the file
        except OSError:
            pass
    try:
        os.replace(temp, target)
    except OSError as e:
        raise error(f"Could not replace {requested} ({e}). {_unchanged(requested)}") from e
    _sync_folder(target.parent)


# ---- build ---------------------------------------------------------------------------------

def _same_file(a, b):
    try:
        return os.path.samefile(a, b)
    except OSError:
        return os.path.realpath(a) == os.path.realpath(b)


def _check_inputs(events_json_path, noaa_data_dir, ncei_csv_path, target, requested):
    """Checks every input before anything is written, so a wrong path fails fast and changes nothing."""
    unchanged = _unchanged(requested)

    def need_file(label, path):
        if not os.path.exists(path):
            raise _MissingInputError(f"{label} not found: {path}. {unchanged}")
        if not os.path.isfile(path):
            raise FlareDatabaseBuildError(f"{label} {path} is not a file. {unchanged}")
        if _same_file(path, target):
            raise FlareDatabaseBuildError(f"{label} {path} is the output database itself. {unchanged}")

    need_file("SSW events file", events_json_path)

    if not os.path.exists(noaa_data_dir):
        raise _MissingInputError(f"NOAA data folder not found: {noaa_data_dir}. {unchanged}")
    if not os.path.isdir(noaa_data_dir):
        raise FlareDatabaseBuildError(f"NOAA data path {noaa_data_dir} is not a folder. {unchanged}")
    try:
        os.listdir(noaa_data_dir)   # a folder with no reports is allowed: it builds a database without NOAA rows
    except OSError as e:
        raise FlareDatabaseBuildError(f"Can't read NOAA data folder {noaa_data_dir} ({e}). {unchanged}") from e

    if ncei_csv_path:
        need_file("NCEI CSV file", ncei_csv_path)
        try:
            with open(ncei_csv_path, newline="") as f:
                columns = csv.DictReader(f).fieldnames or []
        except (OSError, ValueError, csv.Error) as e:
            raise FlareDatabaseBuildError(f"Can't read NCEI CSV file {ncei_csv_path} ({e}). {unchanged}") from e
        missing = [c for c in NCEI_REQUIRED_COLUMNS if c not in columns]
        if missing:
            raise FlareDatabaseBuildError(
                f"NCEI CSV file {ncei_csv_path} has no {' or '.join(missing)} column, so it is not NCEI's "
                f"GOES flare report. {unchanged}")


def _read_input(label, path, loader, requested):
    try:
        return loader(path)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, csv.Error) as e:
        raise FlareDatabaseBuildError(
            f"Could not read {label} {path} ({type(e).__name__}: {e}). {_unchanged(requested)}") from e


# SQLite stores this text in the database as written, so its spacing is kept exactly as earlier builds wrote it
FLARES_TABLE_SQL = """
        CREATE TABLE flares (
            source TEXT NOT NULL,
            begin_time TEXT NOT NULL,
            peak_time TEXT,
            end_time TEXT,
            goes_class TEXT NOT NULL,
            goes_family TEXT NOT NULL,
            goes_magnitude REAL,
            active_region INTEGER,
            position TEXT
        )
    """


def _write_database(path, rows):
    conn = sqlite3.connect(str(path))
    try:
        conn.execute(FLARES_TABLE_SQL)
        # Indexes make getData()'s filters fast even as the table grows; without them, every query would scan the entire table.
        conn.execute("CREATE INDEX idx_source ON flares(source)")
        conn.execute("CREATE INDEX idx_begin ON flares(begin_time)")
        conn.execute("CREATE INDEX idx_family ON flares(goes_family)")
        conn.execute("CREATE INDEX idx_class ON flares(goes_class)")
        conn.execute("CREATE INDEX idx_region ON flares(active_region)")
        conn.executemany(
            "INSERT INTO flares (source, begin_time, peak_time, end_time, "
            "goes_class, goes_family, goes_magnitude, active_region, position) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows
        )
        metadata.record_build(conn, sorted({row[0] for row in rows}))   # same transaction as the rows
        conn.commit()
    finally:
        conn.close()


def _build_locked(events_json_path, noaa_data_dir, ncei_csv_path, target, output_path):
    """The part of build_database() that runs under the write lock; returns how many rows it wrote."""
    _check_replaceable(target, output_path, FlareDatabaseBuildError)   # before the slow part, not after it

    print(f"Loading SSW events from {events_json_path}...")
    ssw_rows = _read_input("SSW events file", events_json_path, _load_ssw_events, output_path)
    print(f"  {len(ssw_rows)} events")

    print(f"Loading NOAA flares from {noaa_data_dir}...")
    noaa_rows = _read_input("NOAA data folder", noaa_data_dir, _load_noaa_flares, output_path)
    print(f"  {len(noaa_rows)} flares")

    ncei_rows = []
    if ncei_csv_path:
        print(f"Loading NCEI flares from {ncei_csv_path}...")
        ncei_rows = _read_input("NCEI CSV file", ncei_csv_path, _load_ncei_flares, output_path)
        print(f"  {len(ncei_rows)} flares")

    # Some NOAA files repeat the same event line; keep one copy of rows that are identical in every column.
    all_rows = list(dict.fromkeys(
        (r["source"], r["begin_time"], r["peak_time"], r["end_time"],
         r["goes_class"], r["goes_class"][0], r["goes_magnitude"], r["active_region"], r.get("position"))
        for r in ssw_rows + noaa_rows + ncei_rows
    ))
    if not all_rows:
        # getData() refuses a database with no flares, so this one would be unusable
        raise FlareDatabaseBuildError(
            f"No flare records were read from the input files; check that they are the right files. "
            f"{_unchanged(output_path)}")

    temp = _new_temp(target, output_path, FlareDatabaseBuildError)
    try:
        _write_database(temp, all_rows)
        stored = _check_candidate(temp)
        if stored != len(all_rows):
            raise FlareDatabaseInvalidError(temp, f"it holds {stored} flares instead of {len(all_rows)}")
        _install(temp, target, output_path, FlareDatabaseBuildError)
    except BaseException as e:
        _remove_temp(temp)
        if isinstance(e, FlareDatabaseBuildError) or not isinstance(e, Exception):
            raise   # already explained, or an interrupt (Ctrl-C) that should stay one
        reason = e.reason if isinstance(e, FlareDatabaseInvalidError) else f"{type(e).__name__}: {e}"
        raise FlareDatabaseBuildError(
            f"Building the new database failed ({reason}). {_unchanged(output_path)}") from e

    return len(all_rows)


def build_database(events_json_path, noaa_data_dir, output_path=None, ncei_csv_path=None):
    """Builds flares.db from local source files.

    events_json_path: path to SSW's events.json
    noaa_data_dir: path to the folder of noaa_data/*.txt files
    output_path: where to write the database (defaults to the standard
                 location get_db_path() looks for)
    ncei_csv_path: optional NCEI science-quality flare report (CSV); adds
                   its flares as source "NCEI"

    Returns the path the database was written to.

    An existing database at output_path is replaced only after the new one has been built and
    checked in full: the inputs are checked and read first, the database is written to a temporary
    file beside it, and that file is moved over the old one in one atomic step. If anything fails,
    FlareDatabaseBuildError (a FileNotFoundError too, for a missing input) is raised and the old
    database is left exactly as it was.

    Only one of build_database(), download_database() and update_database() writes to a database
    file at a time. One that finds another already working on the same file waits up to 30 seconds
    for it to finish, then raises its usual error without changing anything. Reading the database
    (getData(), get_database_info()) never waits.
    """

    output_path = Path(output_path) if output_path else get_db_path()
    target = _replace_target(output_path, FlareDatabaseBuildError)
    _check_inputs(events_json_path, noaa_data_dir, ncei_csv_path, target, output_path)
    # one writer at a time: an update must not commit to a file this build is about to replace
    with write_lock(target, FlareDatabaseBuildError, _unchanged(output_path)):
        count = _build_locked(events_json_path, noaa_data_dir, ncei_csv_path, target, output_path)

    print(f"\nWrote {count} rows to {output_path}")
    return output_path


# ---- download ------------------------------------------------------------------------------

def _download_to(httpx, url, path):
    # streamed to disk chunk by chunk, so a large database is never held in memory. "identity" asks the
    # server not to compress the body, so Content-Length counts exactly the bytes written to the file.
    with httpx.stream("GET", url, timeout=60, follow_redirects=True,
                      headers={"Accept-Encoding": "identity"}) as response:
        response.raise_for_status()
        received = 0
        with open(path, "wb") as f:
            for chunk in response.iter_bytes():
                f.write(chunk)
                received += len(chunk)
            f.flush()
            os.fsync(f.fileno())
        # A connection closed before Content-Length bytes arrived already raises an httpx error; this
        # catches the rest. Content-Length counts the bytes as sent, so a server that compressed the body
        # anyway is checked against the compressed bytes httpx received, not the decompressed ones written
        # (httpx does not report a compressed body that was cut short). The SQLite checks run after this.
        expected = response.headers.get("Content-Length", "").strip()
        encoding = response.headers.get("Content-Encoding", "").strip().lower()
        if expected.isdigit():
            sent = received if encoding in ("", "identity") else response.num_bytes_downloaded
            if sent != int(expected):
                raise FlareDatabaseInvalidError(path, f"the download stopped after {sent} of {expected} bytes")


def download_database(url, output_path=None):
    """Downloads a pre-built flares.db from url to the local database location.

    Use this once a compiled database is hosted somewhere (e.g. a GitHub Release asset); until then,
    use build_database() against a local copy of the source data instead.

    Returns the path the database was written to.

    The file is streamed to a temporary file beside output_path and checked before it replaces
    anything: it must be a complete SQLite database that passes SQLite's integrity check and has a
    'flares' table with the required columns and at least one row. An HTML or JSON error page, an
    empty or cut-off download or a corrupted file raises FlareDatabaseDownloadError, and the existing
    database is left exactly as it was. These checks show the file is a usable flare database; they
    do not show where it came from, so download only from a source you trust.

    While it runs, build_database() and update_database() on the same file wait for it to finish
    (see build_database()).
    """
    import httpx

    output_path = Path(output_path) if output_path else get_db_path()
    target = _replace_target(output_path, FlareDatabaseDownloadError)
    with write_lock(target, FlareDatabaseDownloadError, _unchanged(output_path)):
        _download_locked(httpx, url, target, output_path)
    print("Download complete.")
    return output_path


def _download_locked(httpx, url, target, output_path):
    _check_replaceable(target, output_path, FlareDatabaseDownloadError)

    print(f"Downloading {url} -> {output_path}")
    temp = _new_temp(target, output_path, FlareDatabaseDownloadError)
    try:
        _download_to(httpx, url, temp)
        _check_candidate(temp)
        _install(temp, target, output_path, FlareDatabaseDownloadError)
    except BaseException as e:
        _remove_temp(temp)
        if isinstance(e, FlareDatabaseDownloadError) or not isinstance(e, Exception):
            raise
        unchanged = _unchanged(output_path)
        if isinstance(e, httpx.HTTPStatusError):
            message = f"The server answered HTTP {e.response.status_code} for {url}."
        elif isinstance(e, httpx.TimeoutException):
            message = f"The download from {url} timed out ({type(e).__name__})."
        elif isinstance(e, httpx.HTTPError):
            message = f"The download from {url} failed ({type(e).__name__}: {e})."
        elif isinstance(e, FlareDatabaseInvalidError):
            message = f"The file downloaded from {url} is not a usable flare database: {e.reason}."
        else:
            message = f"The download from {url} failed ({type(e).__name__}: {e})."
        raise FlareDatabaseDownloadError(f"{message} {unchanged}") from e


def _build_cli():
    # Entry point for the `flare-record-build` command. Reads paths from environment variables so the command needs no arguments in the common case (running it inside the dashboard repo).
    events_json = os.environ.get("FLARE_RECORD_EVENTS_JSON", os.path.join("data", "events.json"))
    noaa_dir = os.environ.get("FLARE_RECORD_NOAA_DIR", os.path.join("data", "noaa_data"))
    if not os.path.exists(events_json):
        raise SystemExit(
            f"Can't find {events_json}. Run this from the solar-events-dashboard "
            f"repo root, or set FLARE_RECORD_EVENTS_JSON to its path."
        )
    if not os.path.isdir(noaa_dir):
        raise SystemExit(
            f"Can't find the {noaa_dir}/ folder. Run this from the "
            f"solar-events-dashboard repo root, or set FLARE_RECORD_NOAA_DIR."
        )
    # optional: NCEI's science-quality report, from the env var or the dashboard repo's data/goes_sciquality/
    ncei_csv = os.environ.get("FLARE_RECORD_NCEI_CSV")
    if not ncei_csv:
        found = sorted(Path("data", "goes_sciquality").glob("sci_xrsf-l2-flrpt_geo_*.csv"))
        ncei_csv = str(found[-1]) if found else None
    try:
        build_database(events_json, noaa_dir, ncei_csv_path=ncei_csv)
    except FlareDatabaseBuildError as e:
        raise SystemExit(str(e))   # the message says what failed and that the old database is untouched
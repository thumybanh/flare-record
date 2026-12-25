"""
metadata.py — what the database says about itself: when it was built, when each source was last
updated, and a checksum of the flare records, so a study can name the exact data it used.

The facts that can't be read off the flares live in a small table inside the database file, so
they survive sessions and copies of the file:

    flare_record_meta(key TEXT PRIMARY KEY, value TEXT)
        snapshot_date        when the database was first built (ISO 8601 UTC; date only for the
                             snapshot that ships with the package). Never changed by an update.
        last_updated.<SRC>   when SRC (SSW, NOAA or NCEI) last finished a fully successful update or
                             build (ISO 8601 UTC), written in the same transaction as its rows.
                             A partial update (some downloads failed) or a failed one leaves it
                             as it was. It says the refresh completed, not that the upstream
                             archive is complete.

Databases from earlier builds have no such table; what is not recorded is reported as None.
Record counts, earliest/latest events and the dataset identifier are always computed from the
flares table itself, never stored, so they cannot disagree with the data.

The dataset identifier (dataset_id) is a SHA-256 over the flare records only:

    fields   source, begin_time, peak_time, end_time, goes_class, goes_family, goes_magnitude,
             active_region, position
    source   under its current name (rows still stored as LMSAL count as SSW)
    order    sorted by all of those fields, so storage order and rowids don't matter
    repeats  every row counts, so a record stored twice changes the identifier
    format   the text "flare_record-dataset-v1\\n", then one line per record: a JSON array of the
             nine values in the order above (null for a missing value), compact separators

Metadata timestamps are not part of it. A database without a `position` column hashes as if
that column were all null, which is what adding it later produces.
"""

import hashlib
import json
import sqlite3
from datetime import datetime, timezone

from .db import RENAMED_SOURCES, connect

META_TABLE = "flare_record_meta"
SOURCES = ("SSW", "NOAA", "NCEI")
DATASET_ID_HEADER = "flare_record-dataset-v1\n"
RECORD_FIELDS = ("source", "begin_time", "peak_time", "end_time", "goes_class", "goes_family",
                 "goes_magnitude", "active_region", "position")


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ensure_table(conn):
    conn.execute(f"CREATE TABLE IF NOT EXISTS {META_TABLE} (key TEXT PRIMARY KEY, value TEXT)")


def _set(conn, key, value):
    conn.execute(f"INSERT OR REPLACE INTO {META_TABLE} (key, value) VALUES (?, ?)", (key, value))


def record_build(conn, sources):
    """Stamps a freshly built database: its snapshot date, and the load time of each source it holds."""
    ensure_table(conn)
    now = utc_now()
    _set(conn, "snapshot_date", now)
    for source in sources:
        _set(conn, f"last_updated.{source}", now)


def record_update(conn, source):
    """Stamps one source after a fully successful update. Call inside the transaction that holds its rows."""
    ensure_table(conn)
    _set(conn, f"last_updated.{source}", utc_now())


def _read(conn):
    try:
        return dict(conn.execute(f"SELECT key, value FROM {META_TABLE}"))
    except sqlite3.OperationalError:   # a database from before metadata existed
        return {}


def _has_column(conn, name):
    return name in {row[1] for row in conn.execute("PRAGMA table_info(flares)")}


def _current_name(column="source"):
    """SQL expression that maps stored source names to their current ones."""
    whens = " ".join(f"WHEN '{old}' THEN '{new}'" for old, new in RENAMED_SOURCES.items())
    return f"CASE {column} {whens} ELSE {column} END"


def compute_dataset_id(conn):
    """The SHA-256 described in the module docstring. Streams the rows; nothing is held in memory."""
    has_position = _has_column(conn, "position")
    selected = [_current_name() if f == "source" else "NULL" if f == "position" and not has_position else f
                for f in RECORD_FIELDS]
    order = ", ".join(str(n) for n in range(1, len(RECORD_FIELDS) + 1))   # by output column, so the renamed source sorts as renamed
    digest = hashlib.sha256(DATASET_ID_HEADER.encode("utf-8"))
    cursor = conn.execute(f"SELECT {', '.join(selected)} FROM flares ORDER BY {order}")
    while True:
        batch = cursor.fetchmany(10000)
        if not batch:
            break
        digest.update("".join(json.dumps(row, separators=(",", ":")) + "\n" for row in batch).encode("utf-8"))
    return digest.hexdigest()


def get_database_info():
    """Describes the database getData() reads, so an analysis can say exactly which data it used.

    Returns a dict:
        package_version  the installed flare_record version
        snapshot_date    when the database was first built (ISO 8601 UTC), or None if not recorded
        dataset_id       SHA-256 of the flare records (see the README for what goes into it)
        total_records    number of flares in the database
        sources          {"SSW": {...}, "NOAA": {...}, "NCEI": {...}}, each with
            records         flares stored for this source (0 if the database has none)
            last_updated    last successful update of this source (ISO 8601 UTC), or None
            earliest_event  begin time of its first flare, or None
            latest_event    begin time of its last flare, or None

    last_updated is the last fully successful refresh of that source: an update that only got
    part of its data does not move it, and it does not vouch for the upstream archive itself.
    Everything except snapshot_date and last_updated is computed from the flares themselves,
    all read in one SQLite transaction so they agree with each other.
    Reads only: nothing in the database is changed. The identifier is computed on each call (a
    second or so), so call it once per analysis rather than inside a loop.
    """
    from . import __version__

    conn = connect()
    conn.isolation_level = None   # transactions are explicit below
    try:
        # One read transaction for everything: the metadata, the counts and the identifier all come from
        # the same state of the file, even if an update commits meanwhile (it waits, or in WAL mode is not seen).
        conn.execute("BEGIN")
        meta = _read(conn)
        found = {}
        for stored, count, first, last in conn.execute(
                "SELECT source, COUNT(*), MIN(begin_time), MAX(begin_time) FROM flares GROUP BY source"):
            name = RENAMED_SOURCES.get(stored, stored)
            if name in found:   # a database holding both LMSAL and SSW rows, before they are merged
                old = found[name]
                count, first, last = old[0] + count, min(old[1], first), max(old[2], last)
            found[name] = (count, first, last)
        total = conn.execute("SELECT COUNT(*) FROM flares").fetchone()[0]
        dataset_id = compute_dataset_id(conn)
        conn.execute("COMMIT")
    finally:
        conn.close()

    sources = {}
    for name in SOURCES:
        count, first, last = found.get(name, (0, None, None))
        sources[name] = {"records": count, "last_updated": meta.get(f"last_updated.{name}"),
                         "earliest_event": first, "latest_event": last}
    return {"package_version": __version__, "snapshot_date": meta.get("snapshot_date"),
            "dataset_id": dataset_id, "total_records": total, "sources": sources}

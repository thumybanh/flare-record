"""
Tests for how build_database() and download_database() replace a database file.

Both must leave an existing database byte-for-byte as it was whenever they fail, never leave a
half-written database where none existed, and clean up their temporary files. Every test runs in
temporary folders with HOME and FLARE_RECORD_DB redirected, and no test touches the network: HTTP
responses come from httpx.MockTransport.
"""

import contextlib
import gzip
import hashlib
import json
import os
import sqlite3
import stat
import sys

import httpx
import pytest

import flare_record as fs
from flare_record import db, metadata, setup
from flare_record.exceptions import (
    FlareDatabaseBuildError,
    FlareDatabaseDownloadError,
    FlareDatabaseError,
    FlareDatabaseInvalidError,
)
from flare_record.setup import build_database, download_database

URL = "https://example.org/releases/flares.db"
NCEI_HEADER = "time,start_time,end_time,flare_id,xrsb_irrad,flare_class,active_region\n"


@pytest.fixture(autouse=True)
def isolated(tmp_path_factory, monkeypatch):
    # whatever a test forgets to set, it must not reach ~/.flare_record
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FLARE_RECORD_DB", str(tmp_path_factory.mktemp("guard") / "none.db"))
    monkeypatch.setattr(db, "DEFAULT_DB_PATH", home / ".flare_record" / "flares.db")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def leftovers(folder):
    """Files this package's replacement step may create: .<name>.<random>.tmp and their SQLite sidecars."""
    return sorted(p.name for p in folder.iterdir() if p.name.startswith(".") and ".tmp" in p.name)


def ssw(start, peak, stop, cls, position="N10E10( 3664 )"):
    return {"event_start": start, "event_peak": peak, "event_stop": stop,
            "event_GOES": cls, "event_position": position}


def noaa_line(begin, peak, end, cls, region):
    return f"3000       {begin}   {peak}      {end}  G16  5   XRA  1-8A      {cls}    1.4E-01   {region}\n"


def write_inputs(folder, classes=("X1.7", "X1.2")):
    folder.mkdir(parents=True, exist_ok=True)
    events = folder / "events.json"
    events.write_text(json.dumps([
        ssw("2024/05/14 02:03:00", "02:09:00", "02:19:00", classes[0]),
        ssw("2024/05/14 12:40:00", "12:55:00", "13:05:00", classes[1]),
    ]))
    noaa = folder / "noaa"
    noaa.mkdir(exist_ok=True)
    (noaa / "20240514events.txt").write_text(
        noaa_line("0203", "0209", "0219", classes[0], 3664) + noaa_line("1240", "1255", "1305", classes[1], 3664))
    ncei = folder / "ncei.csv"
    ncei.write_text(NCEI_HEADER + f"2024-05-14 02:09:00,2024-05-14 02:03:00,2024-05-14 02:19:00,1,1e-4,{classes[0]},3664\n")
    return events, noaa, ncei


@pytest.fixture
def inputs(tmp_path):
    return write_inputs(tmp_path / "inputs")


@pytest.fixture
def existing(tmp_path, inputs):
    """A valid database at out/flares.db, as a user would have it, and its checksum."""
    events, noaa, ncei = inputs
    path = build_database(events, noaa, tmp_path / "out" / "flares.db", ncei_csv_path=ncei)
    return path, sha(path)


def rows(path):
    conn = sqlite3.connect(str(path))
    try:
        return conn.execute("SELECT source, goes_class FROM flares ORDER BY source, begin_time").fetchall()
    finally:
        conn.close()


def assert_untouched(path, digest):
    assert path.exists(), "the existing database was removed"
    assert sha(path) == digest, "the existing database was changed"
    assert leftovers(path.parent) == []
    for suffix in ("-journal", "-wal", "-shm"):
        assert not os.path.lexists(str(path) + suffix)


def assert_nothing_written(path):
    assert not os.path.lexists(path), "a database was left where there was none"
    if path.parent.exists():
        assert leftovers(path.parent) == []


# =========================== build_database() ===========================

def test_build_writes_a_complete_database(tmp_path, inputs):
    events, noaa, ncei = inputs
    out = tmp_path / "new" / "flares.db"
    assert build_database(events, noaa, out, ncei_csv_path=ncei) == out
    assert rows(out) == [("NCEI", "X1.7"), ("NOAA", "X1.7"), ("NOAA", "X1.2"), ("SSW", "X1.7"), ("SSW", "X1.2")]
    conn = sqlite3.connect(str(out))
    try:
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        meta = dict(conn.execute(f"SELECT key, value FROM {metadata.META_TABLE}"))
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        conn.close()
    assert {"idx_source", "idx_begin", "idx_family", "idx_class", "idx_region"} <= indexes
    assert set(meta) == {"snapshot_date", "last_updated.SSW", "last_updated.NOAA", "last_updated.NCEI"}
    assert leftovers(out.parent) == []


def test_build_replaces_an_existing_database(tmp_path, existing):
    path, digest = existing
    events, noaa, _ = write_inputs(tmp_path / "other", classes=("M1.0", "M2.0"))
    assert build_database(events, noaa, path) == path
    assert sha(path) != digest
    assert rows(path) == [("NOAA", "M1.0"), ("NOAA", "M2.0"), ("SSW", "M1.0"), ("SSW", "M2.0")]
    assert leftovers(path.parent) == []


def test_build_matches_a_build_into_an_empty_folder(tmp_path, existing):
    # replacing must produce the same records as a first build: nothing of the old file carries over
    path, _ = existing
    events, noaa, _ = write_inputs(tmp_path / "other", classes=("M1.0", "M2.0"))
    build_database(events, noaa, path)
    fresh = build_database(events, noaa, tmp_path / "fresh" / "flares.db")
    assert rows(path) == rows(fresh)


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_build_keeps_the_permissions_of_the_file_it_replaces(tmp_path, existing):
    path, _ = existing
    os.chmod(path, 0o640)
    events, noaa, _ = write_inputs(tmp_path / "other", classes=("M1.0", "M2.0"))
    build_database(events, noaa, path)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o640


@pytest.mark.skipif(os.name != "posix", reason="POSIX umask")
def test_build_gives_a_new_file_ordinary_permissions(tmp_path, inputs):
    events, noaa, _ = inputs
    old = os.umask(0o022)
    try:
        out = build_database(events, noaa, tmp_path / "new.db")
    finally:
        os.umask(old)
    assert stat.S_IMODE(os.stat(out).st_mode) == 0o644   # not the 0o600 of a tempfile.mkstemp file


def test_build_uses_the_configured_path_by_default(tmp_path, inputs, monkeypatch):
    events, noaa, _ = inputs
    target = tmp_path / "configured" / "mine.db"
    monkeypatch.setenv("FLARE_RECORD_DB", str(target))
    assert build_database(events, noaa) == target
    assert rows(target)
    assert not db.DEFAULT_DB_PATH.exists()


def test_build_custom_output_path_creates_folders(tmp_path, inputs):
    events, noaa, _ = inputs
    out = tmp_path / "a" / "b" / "c" / "custom.sqlite"
    assert build_database(events, noaa, out) == out
    assert rows(out)


def test_build_into_a_separate_path_leaves_the_original_alone(tmp_path, existing):
    path, digest = existing
    events, noaa, _ = write_inputs(tmp_path / "other", classes=("M1.0", "M2.0"))
    build_database(events, noaa, tmp_path / "out" / "candidate.db")
    assert sha(path) == digest


@pytest.mark.parametrize("missing", ["ssw", "noaa", "ncei"])
def test_build_missing_input_changes_nothing(tmp_path, existing, inputs, missing):
    path, digest = existing
    events, noaa, ncei = inputs
    args = {"ssw": (tmp_path / "nope.json", noaa, None),
            "noaa": (events, tmp_path / "no_noaa", None),
            "ncei": (events, noaa, tmp_path / "no.csv")}[missing]
    with pytest.raises(FileNotFoundError) as info:   # what a missing input raised before
        build_database(args[0], args[1], path, ncei_csv_path=args[2])
    assert isinstance(info.value, FlareDatabaseBuildError)
    assert "not found" in str(info.value) and "was not changed" in str(info.value)
    assert_untouched(path, digest)


@pytest.mark.parametrize("missing", ["ssw", "noaa", "ncei"])
def test_build_missing_input_writes_nothing_new(tmp_path, inputs, missing):
    events, noaa, ncei = inputs
    out = tmp_path / "out" / "flares.db"
    args = {"ssw": (tmp_path / "nope.json", noaa, None),
            "noaa": (events, tmp_path / "no_noaa", None),
            "ncei": (events, noaa, tmp_path / "no.csv")}[missing]
    with pytest.raises(FlareDatabaseBuildError, match="Nothing was written"):
        build_database(args[0], args[1], out, ncei_csv_path=args[2])
    assert_nothing_written(out)


def _malformed(tmp_path, inputs, kind):
    events, noaa, ncei = inputs
    bad = tmp_path / "bad"
    bad.mkdir(exist_ok=True)
    if kind == "invalid json":
        (bad / "events.json").write_text('[{"event_start": ')
        return bad / "events.json", noaa, None
    if kind == "json object, not a list":
        (bad / "events.json").write_text('{"error": "rate limited"}')
        return bad / "events.json", noaa, None
    if kind == "list of non-objects":
        (bad / "events.json").write_text('["a", "b"]')
        return bad / "events.json", noaa, None
    if kind == "binary events file":
        (bad / "events.json").write_bytes(b"\xff\xfe\x00\x81garbage")
        return bad / "events.json", noaa, None
    if kind == "events path is a folder":
        return bad, noaa, None
    if kind == "noaa path is a file":
        return events, events, None
    if kind == "ncei html page":
        (bad / "ncei.csv").write_text("<!DOCTYPE html><html><body>Service unavailable</body></html>\n")
        return events, noaa, bad / "ncei.csv"
    if kind == "ncei empty file":
        (bad / "ncei.csv").write_text("")
        return events, noaa, bad / "ncei.csv"
    if kind == "ncei not utf-8":
        (bad / "ncei.csv").write_bytes(NCEI_HEADER.encode() + b"2024-05-14 02:09:00,\xff\xfe\n")
        return events, noaa, bad / "ncei.csv"
    raise AssertionError(kind)


MALFORMED = ["invalid json", "json object, not a list", "list of non-objects", "binary events file",
             "events path is a folder", "noaa path is a file", "ncei html page", "ncei empty file",
             "ncei not utf-8"]


@pytest.mark.parametrize("kind", MALFORMED)
def test_build_malformed_input_changes_nothing(tmp_path, existing, inputs, kind):
    path, digest = existing
    events, noaa, ncei = _malformed(tmp_path, inputs, kind)
    with pytest.raises(FlareDatabaseBuildError, match="was not changed"):
        build_database(events, noaa, path, ncei_csv_path=ncei)
    assert_untouched(path, digest)


@pytest.mark.parametrize("kind", MALFORMED)
def test_build_malformed_input_writes_nothing_new(tmp_path, inputs, kind):
    events, noaa, ncei = _malformed(tmp_path, inputs, kind)
    out = tmp_path / "out" / "flares.db"
    with pytest.raises(FlareDatabaseBuildError):
        build_database(events, noaa, out, ncei_csv_path=ncei)
    assert_nothing_written(out)


def test_build_with_no_records_at_all_changes_nothing(tmp_path, existing):
    # every input readable, but nothing in it is a flare: an empty database is never swapped in
    path, digest = existing
    events = tmp_path / "empty.json"
    events.write_text("[]")
    noaa = tmp_path / "empty_noaa"
    noaa.mkdir()
    with pytest.raises(FlareDatabaseBuildError, match="No flare records"):
        build_database(events, noaa, path)
    assert_untouched(path, digest)


def _partial_write(path, rows_):
    # writes and commits part of the database, then fails as a full disk would
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("CREATE TABLE flares (source TEXT, begin_time TEXT, peak_time TEXT, end_time TEXT, goes_class TEXT, "
                     "goes_family TEXT, goes_magnitude REAL, active_region INTEGER, position TEXT)")
        conn.executemany("INSERT INTO flares VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows_[:1])
        conn.commit()
    finally:
        conn.close()
    raise sqlite3.OperationalError("database or disk is full")


def _fail_metadata(conn, sources):
    raise sqlite3.OperationalError("disk I/O error")


def _fail_validation(path):
    raise FlareDatabaseInvalidError(path, "simulated validation failure")


def _fail_replace(src, dst):
    raise PermissionError(13, "Permission denied", str(dst))


FAILURES = {
    "construction": (setup, "_write_database", _partial_write),
    "metadata": (metadata, "record_build", _fail_metadata),
    "validation": (setup, "validate_database", _fail_validation),
    "atomic replace": (os, "replace", _fail_replace),
}


@pytest.mark.parametrize("step", FAILURES)
def test_build_failure_keeps_the_existing_database(tmp_path, existing, monkeypatch, step):
    path, digest = existing
    events, noaa, _ = write_inputs(tmp_path / "other", classes=("M1.0", "M2.0"))
    module, name, fake = FAILURES[step]
    monkeypatch.setattr(module, name, fake)
    with pytest.raises(FlareDatabaseBuildError, match="was not changed"):
        build_database(events, noaa, path)
    monkeypatch.undo()
    assert_untouched(path, digest)
    assert rows(path)[0] == ("NCEI", "X1.7")   # still the original records, and still readable


@pytest.mark.parametrize("step", FAILURES)
def test_build_failure_leaves_no_database_where_there_was_none(tmp_path, inputs, monkeypatch, step):
    events, noaa, _ = inputs
    out = tmp_path / "out" / "flares.db"
    module, name, fake = FAILURES[step]
    monkeypatch.setattr(module, name, fake)
    with pytest.raises(FlareDatabaseBuildError, match="Nothing was written"):
        build_database(events, noaa, out)
    monkeypatch.undo()
    assert_nothing_written(out)


def test_build_failed_integrity_check_keeps_the_existing_database(tmp_path, existing, monkeypatch):
    path, digest = existing
    events, noaa, _ = write_inputs(tmp_path / "other", classes=("M1.0", "M2.0"))
    real_connect = sqlite3.connect

    class Wrapped:
        def __init__(self, conn):
            self._conn = conn

        def execute(self, sql, *args):
            if sql.startswith("PRAGMA integrity_check"):
                return iter([("*** in database main ***",), ("Page 3: btreeInitPage() returns error code 11",)])
            return self._conn.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(self._conn, name)

    monkeypatch.setattr(setup.sqlite3, "connect", lambda *a, **k: Wrapped(real_connect(*a, **k)))
    with pytest.raises(FlareDatabaseBuildError, match="integrity check failed"):
        build_database(events, noaa, path)
    monkeypatch.undo()
    assert_untouched(path, digest)


def test_build_interrupted_by_ctrl_c_cleans_up_and_stays_an_interrupt(tmp_path, existing, monkeypatch):
    path, digest = existing
    events, noaa, _ = write_inputs(tmp_path / "other", classes=("M1.0", "M2.0"))

    def interrupted(conn, sources):
        raise KeyboardInterrupt

    monkeypatch.setattr(metadata, "record_build", interrupted)
    with pytest.raises(KeyboardInterrupt):
        build_database(events, noaa, path)
    monkeypatch.undo()
    assert_untouched(path, digest)


@pytest.mark.parametrize("suffix", ["-journal", "-wal", "-shm"])
def test_build_refuses_while_the_database_may_be_in_use(tmp_path, existing, suffix):
    path, digest = existing
    sidecar = path.with_name(path.name + suffix)
    sidecar.write_bytes(b"")
    events, noaa, _ = write_inputs(tmp_path / "other", classes=("M1.0", "M2.0"))
    with pytest.raises(FlareDatabaseBuildError, match="may be using the database"):
        build_database(events, noaa, path)
    assert sha(path) == digest and sidecar.read_bytes() == b""
    assert leftovers(path.parent) == []


def test_build_refuses_to_overwrite_one_of_its_inputs(tmp_path, inputs):
    events, noaa, ncei = inputs
    before = sha(events)
    with pytest.raises(FlareDatabaseBuildError, match="is the output database itself"):
        build_database(events, noaa, events)
    assert sha(events) == before


def test_build_refuses_a_folder_as_output(tmp_path, inputs):
    events, noaa, _ = inputs
    folder = tmp_path / "a_folder"
    folder.mkdir()
    with pytest.raises(FlareDatabaseBuildError, match="is a folder"):
        build_database(events, noaa, folder)
    assert list(folder.iterdir()) == []


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name != "posix", reason="POSIX symlinks")
def test_build_through_a_symlink_replaces_the_file_it_points_to(tmp_path, existing):
    path, digest = existing
    link = tmp_path / "link.db"
    link.symlink_to(path)
    events, noaa, _ = write_inputs(tmp_path / "other", classes=("M1.0", "M2.0"))
    assert build_database(events, noaa, link) == link
    assert link.is_symlink() and os.path.realpath(link) == os.path.realpath(path)
    assert sha(path) != digest and rows(link) == rows(path)


@pytest.mark.skipif(os.name != "posix" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                    reason="POSIX permissions; root ignores them")
def test_build_into_a_read_only_folder_explains_and_changes_nothing(tmp_path, existing):
    path, digest = existing
    events, noaa, _ = write_inputs(tmp_path / "other", classes=("M1.0", "M2.0"))
    os.chmod(path.parent, 0o555)
    try:
        with pytest.raises(FlareDatabaseBuildError, match="Can't create a temporary file"):
            build_database(events, noaa, path)
    finally:
        os.chmod(path.parent, 0o755)
    assert_untouched(path, digest)


def test_build_cli_reports_a_failure_without_a_traceback(tmp_path, existing, monkeypatch):
    path, digest = existing
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    noaa = tmp_path / "noaa_cli"
    noaa.mkdir()
    monkeypatch.setenv("FLARE_RECORD_EVENTS_JSON", str(bad))
    monkeypatch.setenv("FLARE_RECORD_NOAA_DIR", str(noaa))
    monkeypatch.setenv("FLARE_RECORD_DB", str(path))
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as info:
        setup._build_cli()
    assert "was not changed" in str(info.value)
    assert_untouched(path, digest)


# =========================== download_database() ===========================

@pytest.fixture
def served(tmp_path, monkeypatch):
    """serve(handler) makes httpx.stream answer from handler instead of the network; returns the calls."""
    calls = []

    def serve(handler):
        @contextlib.contextmanager
        def stream(method, url, **kwargs):
            calls.append((method, url, kwargs))
            with httpx.Client(transport=httpx.MockTransport(handler)) as client:
                with client.stream(method, url, headers=kwargs.get("headers")) as response:
                    yield response
        monkeypatch.setattr(httpx, "stream", stream)
        return calls
    return serve


def answer(content, status=200, **headers):
    return lambda request: httpx.Response(status, content=content, headers=headers)


@pytest.fixture
def good_db(tmp_path):
    """The bytes of a valid database different from `existing`."""
    events, noaa, _ = write_inputs(tmp_path / "good_inputs", classes=("M5.0", "X2.0"))
    return build_database(events, noaa, tmp_path / "good" / "flares.db").read_bytes()


def make_db(path, create, insert=None):
    conn = sqlite3.connect(str(path))
    try:
        conn.execute(create)
        if insert:
            conn.execute(insert)
        conn.commit()
    finally:
        conn.close()
    return path.read_bytes()


def legacy_db(tmp_path):
    # a database from an early version: no position column, no metadata table, source still LMSAL
    return make_db(tmp_path / "legacy.db",
                   "CREATE TABLE flares (source TEXT, begin_time TEXT, peak_time TEXT, end_time TEXT, "
                   "goes_class TEXT, goes_family TEXT, goes_magnitude REAL, active_region INTEGER)",
                   "INSERT INTO flares VALUES ('LMSAL', '2024-05-14T02:03:00', '2024-05-14T02:09:00', "
                   "'2024-05-14T02:19:00', 'X1.7', 'X', 1.7, 3664)")


def test_download_writes_a_valid_database(tmp_path, served, good_db):
    calls = served(answer(good_db))
    out = tmp_path / "dl" / "flares.db"
    assert download_database(URL, out) == out
    assert out.read_bytes() == good_db
    assert leftovers(out.parent) == []
    method, url, kwargs = calls[0]
    assert (method, url) == ("GET", URL)
    assert kwargs.get("follow_redirects") is True and kwargs.get("timeout") == 60   # as before


def test_download_replaces_an_existing_database(served, existing, good_db):
    path, digest = existing
    served(answer(good_db))
    assert download_database(URL, path) == path
    assert path.read_bytes() == good_db
    assert leftovers(path.parent) == []


def test_download_uses_the_configured_path_by_default(tmp_path, served, good_db, monkeypatch):
    target = tmp_path / "configured" / "mine.db"
    monkeypatch.setenv("FLARE_RECORD_DB", str(target))
    served(answer(good_db))
    assert download_database(URL) == target
    assert target.read_bytes() == good_db
    assert not db.DEFAULT_DB_PATH.exists()


def test_download_accepts_a_database_from_an_earlier_version_unchanged(tmp_path, served, existing):
    # validation must not migrate it, add the metadata table, or run the first-use copy
    path, _ = existing
    legacy = legacy_db(tmp_path)
    served(answer(legacy))
    download_database(URL, path)
    assert path.read_bytes() == legacy
    assert not db.DEFAULT_DB_PATH.exists()


def test_download_refuses_a_redirect_that_was_not_followed(tmp_path, served, good_db):
    def handler(request):
        if request.url.path.endswith("old.db"):
            return httpx.Response(302, headers={"Location": URL})
        return httpx.Response(200, content=good_db)
    served(handler)   # the fake stream does not follow redirects, so a 302 must be refused, not saved
    out = tmp_path / "flares.db"
    with pytest.raises(FlareDatabaseDownloadError, match="HTTP 302"):
        download_database("https://example.org/old.db", out)
    assert_nothing_written(out)


def _bad_content(tmp_path, good_db, kind):
    if kind == "html page":
        return b"<!DOCTYPE html>\n<html><head><title>Rate limit</title></head><body>Try later</body></html>"
    if kind == "json error":
        return b'{"message": "Not Found", "documentation_url": "https://docs.github.com"}'
    if kind == "empty":
        return b""
    if kind == "plain text":
        return b"Service temporarily unavailable\n"
    if kind == "truncated sqlite":
        return good_db[: len(good_db) // 2]
    if kind == "header only":
        return good_db[:60]
    if kind == "corrupted sqlite":
        page = int.from_bytes(good_db[16:18], "big")
        return good_db[:page] + b"\xa5" * (len(good_db) - page)
    if kind == "wrong schema":
        return make_db(tmp_path / "other.db", "CREATE TABLE events (id INTEGER, name TEXT)",
                       "INSERT INTO events VALUES (1, 'x')")
    if kind == "missing columns":
        return make_db(tmp_path / "cols.db", "CREATE TABLE flares (source TEXT, begin_time TEXT)",
                       "INSERT INTO flares VALUES ('SSW', '2024-05-14T02:03:00')")
    if kind == "no flares":
        return make_db(tmp_path / "nofl.db",
                       "CREATE TABLE flares (source TEXT, begin_time TEXT, peak_time TEXT, end_time TEXT, "
                       "goes_class TEXT, goes_family TEXT, goes_magnitude REAL, active_region INTEGER)")
    raise AssertionError(kind)


BAD_CONTENT = {
    "html page": "HTML", "json error": "JSON", "empty": "empty", "plain text": "not a SQLite database",
    "truncated sqlite": "truncated", "header only": "truncated", "corrupted sqlite": "usable flare database",
    "wrong schema": "missing the 'flares' table", "missing columns": "missing columns",
    "no flares": "flares table is empty",
}


@pytest.mark.parametrize("kind", BAD_CONTENT)
def test_download_of_bad_content_keeps_the_existing_database(tmp_path, served, existing, good_db, kind):
    path, digest = existing
    served(answer(_bad_content(tmp_path, good_db, kind), **{"Content-Type": "application/octet-stream"}))
    with pytest.raises(FlareDatabaseDownloadError, match="was not changed") as info:
        download_database(URL, path)
    assert BAD_CONTENT[kind] in str(info.value)
    assert_untouched(path, digest)


@pytest.mark.parametrize("kind", BAD_CONTENT)
def test_download_of_bad_content_writes_nothing_new(tmp_path, served, good_db, kind):
    served(answer(_bad_content(tmp_path, good_db, kind)))
    out = tmp_path / "dl" / "flares.db"
    with pytest.raises(FlareDatabaseDownloadError, match="Nothing was written"):
        download_database(URL, out)
    assert_nothing_written(out)


@pytest.mark.parametrize("status", [404, 500, 503])
def test_download_http_error_keeps_the_existing_database(served, existing, good_db, status):
    path, digest = existing
    served(answer(b"<html>error</html>", status=status))
    with pytest.raises(FlareDatabaseDownloadError, match=f"HTTP {status}"):
        download_database(URL, path)
    assert_untouched(path, digest)


@pytest.mark.parametrize("status", [404, 500])
def test_download_http_error_writes_nothing_new(tmp_path, served, status):
    served(answer(b"nope", status=status))
    out = tmp_path / "dl" / "flares.db"
    with pytest.raises(FlareDatabaseDownloadError):
        download_database(URL, out)
    assert_nothing_written(out)


class _CutOff(httpx.SyncByteStream):
    """A response body that delivers part of the file and then loses the connection."""

    def __init__(self, data):
        self.data = data

    def __iter__(self):
        yield self.data[:4096]
        yield self.data[4096:8192]
        raise httpx.ReadError("connection reset by peer")


def test_download_interrupted_midway_keeps_the_existing_database(served, existing, good_db):
    path, digest = existing
    served(lambda request: httpx.Response(200, stream=_CutOff(good_db)))
    with pytest.raises(FlareDatabaseDownloadError, match="ReadError"):
        download_database(URL, path)
    assert_untouched(path, digest)


def test_download_interrupted_midway_writes_nothing_new(tmp_path, served, good_db):
    served(lambda request: httpx.Response(200, stream=_CutOff(good_db)))
    out = tmp_path / "dl" / "flares.db"
    with pytest.raises(FlareDatabaseDownloadError):
        download_database(URL, out)
    assert_nothing_written(out)


def test_download_shorter_than_its_content_length_is_rejected(served, existing, good_db):
    # the connection closes cleanly but early: fewer bytes than the server announced
    path, digest = existing
    half = good_db[: len(good_db) // 2]
    served(lambda request: httpx.Response(200, stream=httpx.ByteStream(half),
                                          headers={"Content-Length": str(len(good_db))}))
    with pytest.raises(FlareDatabaseDownloadError, match=f"stopped after {len(half)} of {len(good_db)} bytes"):
        download_database(URL, path)
    assert_untouched(path, digest)


@pytest.mark.parametrize("error", [httpx.ReadTimeout, httpx.ConnectTimeout])
def test_download_timeout_keeps_the_existing_database(served, existing, error):
    path, digest = existing

    def handler(request):
        raise error("timed out", request=request)
    served(handler)
    with pytest.raises(FlareDatabaseDownloadError, match="timed out"):
        download_database(URL, path)
    assert_untouched(path, digest)


def test_download_network_failure_keeps_the_existing_database(served, existing):
    path, digest = existing

    def handler(request):
        raise httpx.ConnectError("name or service not known", request=request)
    served(handler)
    with pytest.raises(FlareDatabaseDownloadError, match="ConnectError"):
        download_database(URL, path)
    assert_untouched(path, digest)


def test_download_replace_failure_keeps_the_existing_database(served, existing, good_db, monkeypatch):
    path, digest = existing
    served(answer(good_db))
    monkeypatch.setattr(os, "replace", _fail_replace)
    with pytest.raises(FlareDatabaseDownloadError, match="Could not replace"):
        download_database(URL, path)
    monkeypatch.undo()
    assert_untouched(path, digest)


def test_download_replace_failure_writes_nothing_new(tmp_path, served, good_db, monkeypatch):
    served(answer(good_db))
    monkeypatch.setattr(os, "replace", _fail_replace)
    out = tmp_path / "dl" / "flares.db"
    with pytest.raises(FlareDatabaseDownloadError):
        download_database(URL, out)
    monkeypatch.undo()
    assert_nothing_written(out)


def test_download_interrupted_by_ctrl_c_cleans_up(served, existing, good_db):
    path, digest = existing

    class Interrupted(httpx.SyncByteStream):
        def __iter__(self):
            yield good_db[:4096]
            raise KeyboardInterrupt
    served(lambda request: httpx.Response(200, stream=Interrupted()))
    with pytest.raises(KeyboardInterrupt):
        download_database(URL, path)
    assert_untouched(path, digest)


@pytest.mark.parametrize("suffix", ["-journal", "-wal", "-shm"])
def test_download_refuses_while_the_database_may_be_in_use(served, existing, good_db, suffix):
    path, digest = existing
    calls = served(answer(good_db))
    path.with_name(path.name + suffix).write_bytes(b"")
    with pytest.raises(FlareDatabaseDownloadError, match="may be using the database"):
        download_database(URL, path)
    assert sha(path) == digest
    assert calls == []   # refused before downloading anything


def test_download_custom_output_path_creates_folders(tmp_path, served, good_db):
    served(answer(good_db))
    out = tmp_path / "x" / "y" / "z" / "copy.sqlite"
    assert download_database(URL, out) == out
    assert out.read_bytes() == good_db


def test_download_to_a_separate_path_leaves_the_original_alone(tmp_path, served, existing, good_db):
    path, digest = existing
    served(answer(good_db))
    download_database(URL, path.with_name("candidate.db"))
    assert sha(path) == digest


def test_download_streams_in_chunks(tmp_path, served, good_db):
    # the body arrives in many pieces and is written as it comes, not collected first
    class Chunks(httpx.SyncByteStream):
        sent = 0

        def __iter__(self):
            for i in range(0, len(good_db), 1024):
                Chunks.sent += 1
                yield good_db[i:i + 1024]
    served(lambda request: httpx.Response(200, stream=Chunks()))
    out = tmp_path / "chunked.db"
    download_database(URL, out)
    assert out.read_bytes() == good_db and Chunks.sent == -(-len(good_db) // 1024)


class Pieces(httpx.SyncByteStream):
    """A body that arrives in pieces, as it would over a network (httpx then counts the bytes received)."""

    def __init__(self, body, size=512):
        self.body, self.size = body, size

    def __iter__(self):
        for i in range(0, len(self.body), self.size):
            yield self.body[i:i + self.size]


def test_download_asks_for_an_uncompressed_body(tmp_path, served, good_db):
    seen = []

    def handler(request):
        seen.append(request.headers.get("Accept-Encoding"))
        return httpx.Response(200, content=good_db, headers={"Content-Length": str(len(good_db))})
    served(handler)
    download_database(URL, tmp_path / "plain.db")
    assert seen == ["identity"]


def test_download_compressed_anyway_is_decompressed_and_checked(tmp_path, served, good_db):
    # a server that ignores Accept-Encoding: identity; Content-Length then counts the compressed bytes
    packed = gzip.compress(good_db)
    served(lambda request: httpx.Response(200, stream=Pieces(packed), headers={
        "Content-Encoding": "gzip", "Content-Length": str(len(packed))}))
    out = tmp_path / "gz.db"
    download_database(URL, out)
    assert out.read_bytes() == good_db
    assert leftovers(out.parent) == []


def test_download_compressed_and_cut_short_is_rejected(served, existing, good_db):
    # httpx decompresses a truncated gzip body without complaint; the compressed byte count catches it
    path, digest = existing
    packed = gzip.compress(good_db)
    half = packed[: len(packed) // 2]
    served(lambda request: httpx.Response(200, stream=Pieces(half), headers={
        "Content-Encoding": "gzip", "Content-Length": str(len(packed))}))
    with pytest.raises(FlareDatabaseDownloadError, match=f"stopped after {len(half)} of {len(packed)} bytes"):
        download_database(URL, path)
    assert_untouched(path, digest)


def test_new_errors_are_flare_database_errors():
    assert issubclass(fs.FlareDatabaseBuildError, FlareDatabaseError)
    assert issubclass(fs.FlareDatabaseDownloadError, FlareDatabaseError)


def test_existing_exceptions_import_and_behave_as_before(tmp_path):
    # every name importable before this change still is, from both places, and keeps its message
    from flare_record import FlareDatabaseError as A, FlareDatabaseInvalidError as B, FlareDatabaseNotFoundError as C
    from flare_record.exceptions import FlareDatabaseError as A2, FlareDatabaseInvalidError as B2
    from flare_record.exceptions import FlareDatabaseNotFoundError as C2
    assert (A, B, C) == (A2, B2, C2)
    assert {"FlareDatabaseError", "FlareDatabaseNotFoundError", "FlareDatabaseInvalidError",
            "FlareDatabaseBuildError", "FlareDatabaseDownloadError"} <= set(fs.__all__)
    invalid = B(tmp_path / "x.db", "the flares table is empty")
    assert str(invalid) == (f"The flare database at {tmp_path / 'x.db'} is invalid: the flares table is empty\n"
                            f"Rebuild it with:\n    flare-record-build")
    assert (invalid.path, invalid.reason) == (tmp_path / "x.db", "the flares table is empty")
    assert issubclass(B, A) and issubclass(C, A)


def test_catching_flare_database_error_catches_every_failure(tmp_path, served, monkeypatch):
    events, noaa, _ = write_inputs(tmp_path / "inputs")
    events.write_text("{ not json")
    with pytest.raises(FlareDatabaseError):
        build_database(events, noaa, tmp_path / "out.db")
    with pytest.raises(FlareDatabaseError):
        build_database(tmp_path / "missing.json", noaa, tmp_path / "out.db")
    served(answer(b"<html>not found</html>", status=404))
    with pytest.raises(FlareDatabaseError):
        download_database(URL, tmp_path / "out.db")
    monkeypatch.setenv("FLARE_RECORD_DB", str(tmp_path / "out.db"))
    with pytest.raises(FlareDatabaseError):
        fs.getData()


def test_a_missing_build_input_is_still_a_file_not_found_error(tmp_path, inputs):
    _, noaa, _ = inputs
    with pytest.raises(FileNotFoundError):
        build_database(tmp_path / "missing.json", noaa, tmp_path / "out.db")
    with pytest.raises(FlareDatabaseBuildError):
        build_database(tmp_path / "missing.json", noaa, tmp_path / "out.db")

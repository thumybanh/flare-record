"""
Tests for the write lock shared by build_database(), download_database() and update_database().

The point of the lock: an update that has a database open must never have its rows lost because a
build or download moved a new file into place meanwhile, and a crashed or killed writer must never
block the others. The other writers run in separate Python processes, as they would for users who
run flare-record-update while a script calls build_database(). No test touches the network.
"""

import contextlib
import errno
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time

import httpx
import pytest

import flare_record as fs
from flare_record import _lock, db, setup, update
from flare_record.exceptions import FlareDatabaseBuildError, FlareDatabaseDownloadError, FlareDatabaseError
from flare_record.setup import build_database, download_database
from flare_record.update import update_database

URL = "https://example.org/releases/flares.db"
MARKER = ("SSW", "2030-01-01T00:00:00", None, None, "C1.0", "C", 1.0, None, None)   # the row the fake update adds

# Holds the lock on argv[1] until the file argv[3] appears; says so by creating argv[2].
HOLDER = r"""
import os, sys, time
from flare_record import _lock
from flare_record.exceptions import FlareDatabaseError
database, ready, release = sys.argv[1:4]
with _lock.write_lock(database, FlareDatabaseError, ""):
    open(ready, "w").close()
    deadline = time.monotonic() + 60
    while not os.path.exists(release) and time.monotonic() < deadline:
        time.sleep(0.02)
"""

# build_database() that stops, inside the lock, just before writing the new database.
SLOW_BUILD = r"""
import os, sys, time
from flare_record import setup
database, ready, release, events, noaa = sys.argv[1:6]
original = setup._write_database
def slow(path, rows):
    open(ready, "w").close()
    deadline = time.monotonic() + 60
    while not os.path.exists(release) and time.monotonic() < deadline:
        time.sleep(0.02)
    original(path, rows)
setup._write_database = slow
setup.build_database(events, noaa, database)
"""

# update_database() whose SSW step stops with the database open (no transaction yet, so no journal
# file), then adds MARKER: like a real update waiting on the network between two sources.
SLOW_UPDATE = r"""
import json, os, sys, time
from flare_record import update
database, ready, release, marker = sys.argv[1:5]
def slow_ssw(conn, since=None, notes=None):
    open(ready, "w").close()
    deadline = time.monotonic() + 60
    while not os.path.exists(release) and time.monotonic() < deadline:
        time.sleep(0.02)
    conn.execute("INSERT INTO flares (source, begin_time, peak_time, end_time, goes_class, goes_family, "
                 "goes_magnitude, active_region, position) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", json.loads(marker))
    return 1
update._update_ssw = slow_ssw
print(json.dumps(update.update_database("SSW", output_path=database)))
"""


@pytest.fixture(autouse=True)
def isolated(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FLARE_RECORD_DB", str(tmp_path_factory.mktemp("guard") / "none.db"))
    monkeypatch.setattr(db, "DEFAULT_DB_PATH", home / ".flare_record" / "flares.db")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_inputs(folder, cls="X1.7"):
    folder.mkdir(parents=True, exist_ok=True)
    events = folder / "events.json"
    events.write_text(json.dumps([{"event_start": "2024/05/14 02:03:00", "event_peak": "02:09:00",
                                   "event_stop": "02:19:00", "event_GOES": cls,
                                   "event_position": "N10E10( 3664 )"}]))
    noaa = folder / "noaa"
    noaa.mkdir(exist_ok=True)
    return events, noaa


@pytest.fixture
def existing(tmp_path):
    events, noaa = write_inputs(tmp_path / "inputs")
    path = build_database(events, noaa, tmp_path / "out" / "flares.db")
    return path, sha(path)


def classes(path):
    conn = sqlite3.connect(str(path))
    try:
        return sorted(r[0] for r in conn.execute("SELECT goes_class FROM flares"))
    finally:
        conn.close()


def has_marker(path):
    conn = sqlite3.connect(str(path))
    try:
        return conn.execute("SELECT COUNT(*) FROM flares WHERE begin_time = ?", (MARKER[1],)).fetchone()[0] == 1
    finally:
        conn.close()


class Process:
    """A Python script in its own process that signals through files once it holds the lock."""

    def __init__(self, tmp_path, script, *args):
        self.ready = tmp_path / f"ready-{id(self)}"
        self.release_file = tmp_path / f"release-{id(self)}"
        self.proc = subprocess.Popen(
            [sys.executable, "-c", script, *map(str, args[:1]), str(self.ready), str(self.release_file),
             *map(str, args[1:])],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = time.monotonic() + 30
        while not self.ready.exists():
            if self.proc.poll() is not None:
                raise AssertionError(f"the other process exited early:\n{self.proc.stderr.read()}")
            if time.monotonic() > deadline:
                self.proc.kill()
                raise AssertionError("the other process never took the lock")
            time.sleep(0.02)

    def release(self):
        self.release_file.touch()

    def release_later(self, seconds):
        threading.Timer(seconds, self.release).start()

    def finish(self):
        self.release()
        out, err = self.proc.communicate(timeout=60)
        assert self.proc.returncode == 0, err
        return out

    def close(self):
        if self.proc.poll() is None:
            self.release()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        for stream in (self.proc.stdout, self.proc.stderr):
            stream.close()


@pytest.fixture
def spawn(tmp_path):
    started = []

    def start(script, *args):
        process = Process(tmp_path, script, *args)
        started.append(process)
        return process
    yield start
    for process in started:
        process.close()


@pytest.fixture
def short_wait(monkeypatch):
    monkeypatch.setattr(_lock, "LOCK_TIMEOUT", 0.3)


@pytest.fixture
def fake_ssw_update(monkeypatch):
    """update_database()'s SSW step, without the network: adds MARKER."""
    calls = []

    def fake(conn, since=None, notes=None):
        calls.append(1)
        conn.execute("INSERT INTO flares (source, begin_time, peak_time, end_time, goes_class, goes_family, "
                     "goes_magnitude, active_region, position) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", MARKER)
        return 1
    monkeypatch.setattr(update, "_update_ssw", fake)
    return calls


def serve(monkeypatch, content):
    calls = []

    @contextlib.contextmanager
    def stream(method, url, **kwargs):
        calls.append(url)
        handler = lambda request: httpx.Response(200, content=content)   # noqa: E731
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            with client.stream(method, url) as response:
                yield response
    monkeypatch.setattr(httpx, "stream", stream)
    return calls


# ---- an update is never lost to a replacement ----

def test_update_started_during_a_build_waits_and_keeps_its_rows(tmp_path, existing, spawn, fake_ssw_update):
    # Without the lock, the update would add its row to the old file while the build was still running,
    # report success, and lose the row when the build moved the new file into place.
    path, _ = existing
    events, noaa = write_inputs(tmp_path / "new_inputs", cls="M2.0")
    builder = spawn(SLOW_BUILD, path, events, noaa)
    builder.release_later(0.5)
    assert update_database("SSW", output_path=path) == {"SSW": {"added": 1}}
    builder.finish()
    assert has_marker(path), "the update's row was lost"
    assert "M2.0" in classes(path)   # and it went into the new database


def test_build_started_during_an_update_cannot_lose_its_rows(tmp_path, existing, spawn, short_wait):
    # The update has the database open and is about to write (no journal file exists yet, so the
    # sidecar check alone would not stop a replacement). The build gives up instead of replacing it.
    path, _ = existing
    updater = spawn(SLOW_UPDATE, path, json.dumps(MARKER))
    events, noaa = write_inputs(tmp_path / "new_inputs", cls="M2.0")
    with pytest.raises(FlareDatabaseBuildError, match="Another flare_record operation"):
        build_database(events, noaa, path)
    assert json.loads(updater.finish().strip().splitlines()[-1]) == {"SSW": {"added": 1}}
    assert has_marker(path) and "M2.0" not in classes(path)


def test_download_started_during_an_update_cannot_lose_its_rows(tmp_path, existing, spawn, short_wait, monkeypatch):
    path, _ = existing
    calls = serve(monkeypatch, b"never sent")
    updater = spawn(SLOW_UPDATE, path, json.dumps(MARKER))
    with pytest.raises(FlareDatabaseDownloadError, match="Another flare_record operation"):
        download_database(URL, path)
    assert calls == []   # gave up before downloading anything
    assert json.loads(updater.finish().strip().splitlines()[-1]) == {"SSW": {"added": 1}}
    assert has_marker(path)


def test_build_waits_for_another_writer_then_replaces(tmp_path, existing, spawn):
    path, digest = existing
    holder = spawn(HOLDER, path)
    holder.release_later(0.5)
    events, noaa = write_inputs(tmp_path / "new_inputs", cls="M2.0")
    started = time.monotonic()
    build_database(events, noaa, path)
    assert time.monotonic() - started >= 0.4   # it waited for the other writer
    assert classes(path) == ["M2.0"] and sha(path) != digest


def test_download_waits_for_another_writer_then_replaces(tmp_path, existing, spawn, monkeypatch):
    path, _ = existing
    events, noaa = write_inputs(tmp_path / "good_inputs", cls="X2.0")
    good = build_database(events, noaa, tmp_path / "good" / "flares.db").read_bytes()
    serve(monkeypatch, good)
    holder = spawn(HOLDER, path)
    holder.release_later(0.5)
    download_database(URL, path)
    assert path.read_bytes() == good


# ---- waiting is bounded, and nothing changes when it runs out ----

def test_build_gives_up_after_the_timeout_and_changes_nothing(tmp_path, existing, spawn, short_wait):
    path, digest = existing
    spawn(HOLDER, path)
    events, noaa = write_inputs(tmp_path / "new_inputs", cls="M2.0")
    started = time.monotonic()
    with pytest.raises(FlareDatabaseBuildError, match="waited 0.3 s.*was not changed"):
        build_database(events, noaa, path)
    assert time.monotonic() - started < 5
    assert sha(path) == digest
    assert not [p for p in path.parent.iterdir() if p.name.endswith(".tmp")]


def test_download_gives_up_after_the_timeout_and_changes_nothing(existing, spawn, short_wait, monkeypatch):
    path, digest = existing
    calls = serve(monkeypatch, b"never sent")
    spawn(HOLDER, path)
    with pytest.raises(FlareDatabaseDownloadError, match="waited 0.3 s.*was not changed"):
        download_database(URL, path)
    assert calls == [] and sha(path) == digest


def test_update_gives_up_after_the_timeout_and_changes_nothing(existing, spawn, short_wait, fake_ssw_update):
    path, digest = existing
    spawn(HOLDER, path)
    with pytest.raises(FlareDatabaseError, match="waited 0.3 s.*Nothing was changed"):
        update_database("SSW", output_path=path)
    assert fake_ssw_update == [] and sha(path) == digest


def test_update_cli_reports_a_busy_database_without_a_traceback(existing, spawn, short_wait, monkeypatch,
                                                               fake_ssw_update):
    path, digest = existing
    monkeypatch.setenv("FLARE_RECORD_DB", str(path))
    spawn(HOLDER, path)
    with pytest.raises(SystemExit) as stopped:
        update._update_cli(["--source", "ssw"])
    assert "Another flare_record operation" in str(stopped.value.code)
    assert fake_ssw_update == [] and sha(path) == digest


# ---- no stale locks ----

def test_a_killed_writer_leaves_no_stale_lock(tmp_path, existing, spawn, monkeypatch):
    path, _ = existing
    monkeypatch.setattr(_lock, "LOCK_TIMEOUT", 5)   # Windows may take a moment to release a dead process's locks
    holder = spawn(HOLDER, path)
    holder.proc.kill()   # SIGKILL on POSIX, TerminateProcess on Windows: no cleanup code runs
    holder.proc.wait()
    events, noaa = write_inputs(tmp_path / "new_inputs", cls="M2.0")
    build_database(events, noaa, path)   # no waiting out a stale lock: the operating system released it
    assert classes(path) == ["M2.0"]
    assert _lock.lock_path(path).exists()   # the file stays; only the lock on it went away


def test_a_failed_build_releases_the_lock(tmp_path, existing, short_wait, spawn):
    path, digest = existing
    events, noaa = write_inputs(tmp_path / "bad_inputs")
    events.write_text("{ not json")
    with pytest.raises(FlareDatabaseBuildError):
        build_database(events, noaa, path)
    holder = spawn(HOLDER, path)   # another process gets the lock straight away
    holder.finish()
    assert sha(path) == digest


def test_a_build_interrupted_by_ctrl_c_releases_the_lock(tmp_path, existing, short_wait, spawn, monkeypatch):
    path, digest = existing

    def interrupted(path, rows):
        raise KeyboardInterrupt
    monkeypatch.setattr(setup, "_write_database", interrupted)
    events, noaa = write_inputs(tmp_path / "new_inputs", cls="M2.0")
    with pytest.raises(KeyboardInterrupt):
        build_database(events, noaa, path)
    spawn(HOLDER, path).finish()
    assert sha(path) == digest


def test_ctrl_c_while_waiting_changes_nothing(tmp_path, existing, spawn, monkeypatch):
    path, digest = existing
    holder = spawn(HOLDER, path)

    class Clock:   # _lock's view of the time module only; the real time.sleep stays as it is
        monotonic = staticmethod(time.monotonic)

        @staticmethod
        def sleep(seconds):
            raise KeyboardInterrupt
    monkeypatch.setattr(_lock, "time", Clock)
    events, noaa = write_inputs(tmp_path / "new_inputs", cls="M2.0")
    with pytest.raises(KeyboardInterrupt):
        build_database(events, noaa, path)
    holder.finish()
    assert sha(path) == digest
    assert not [p for p in path.parent.iterdir() if p.name.endswith(".tmp")]


def test_a_failed_update_releases_the_lock(existing, short_wait, spawn, monkeypatch):
    path, digest = existing

    def broken(conn, since=None, notes=None):
        raise RuntimeError("the network is down")
    monkeypatch.setattr(update, "_update_ssw", broken)
    assert "error" in update_database("SSW", output_path=path)["SSW"]
    spawn(HOLDER, path).finish()


# ---- what the lock covers ----

def test_two_writers_in_one_process_also_take_turns(tmp_path, existing, short_wait):
    path, digest = existing
    events, noaa = write_inputs(tmp_path / "new_inputs", cls="M2.0")
    with _lock.write_lock(path, FlareDatabaseError, ""):
        with pytest.raises(FlareDatabaseBuildError, match="Another flare_record operation"):
            build_database(events, noaa, path)
    assert sha(path) == digest


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name != "posix", reason="POSIX symlinks")
def test_a_symlink_and_its_target_share_one_lock(tmp_path, existing, spawn, short_wait):
    path, digest = existing
    link = tmp_path / "link.db"
    link.symlink_to(path)
    spawn(HOLDER, path)
    events, noaa = write_inputs(tmp_path / "new_inputs", cls="M2.0")
    with pytest.raises(FlareDatabaseBuildError, match="Another flare_record operation"):
        build_database(events, noaa, link)
    assert sha(path) == digest


def test_readers_never_wait_for_the_lock(existing, spawn, monkeypatch):
    path, digest = existing
    monkeypatch.setenv("FLARE_RECORD_DB", str(path))
    monkeypatch.setattr(_lock, "LOCK_TIMEOUT", 60)   # a reader that took the lock would hang for a minute
    spawn(HOLDER, path)
    started = time.monotonic()
    assert len(fs.getData()) == 1
    assert fs.get_database_info()["total_records"] == 1
    assert time.monotonic() - started < 10
    assert sha(path) == digest


def test_reading_creates_no_lock_file(tmp_path, existing, monkeypatch):
    path, _ = existing
    copy = tmp_path / "read_only_use" / "flares.db"
    copy.parent.mkdir()
    copy.write_bytes(path.read_bytes())
    monkeypatch.setenv("FLARE_RECORD_DB", str(copy))
    fs.getData()
    fs.get_database_info()
    assert sorted(p.name for p in copy.parent.iterdir()) == ["flares.db"]


def test_writers_on_different_files_do_not_wait_for_each_other(tmp_path, existing, spawn, short_wait):
    path, _ = existing
    spawn(HOLDER, path)
    events, noaa = write_inputs(tmp_path / "new_inputs", cls="M2.0")
    other = build_database(events, noaa, tmp_path / "elsewhere" / "flares.db")
    assert classes(other) == ["M2.0"]


def test_update_of_a_missing_custom_path_still_says_not_found(tmp_path):
    missing = tmp_path / "no_such_folder" / "flares.db"
    with pytest.raises(fs.FlareDatabaseNotFoundError):
        update_database("SSW", output_path=missing)
    assert not missing.parent.exists()   # no folder or lock file appears for a database that isn't there


def test_lock_file_sits_beside_the_database(existing):
    path, _ = existing
    assert str(_lock.lock_path(path)) == os.path.realpath(path) + ".lock"
    assert _lock.lock_path(path).read_bytes() == b""


# ---- the first-use copy of the shipped snapshot ----

FIRST_USE = r"""
import sys
from flare_record import db, get_database_info
from pathlib import Path
db.DEFAULT_DB_PATH = Path(sys.argv[1])
print(get_database_info()["total_records"])
"""


def test_first_use_copy_never_overwrites_a_database_that_appeared_meanwhile(tmp_path, existing, monkeypatch):
    # a build or download that finishes while getData() is copying the snapshot must keep its database
    built, digest = existing
    target = db.DEFAULT_DB_PATH
    copy = db.shutil.copyfile

    def copy_then_build_finishes(source, destination):
        copy(source, destination)
        target.write_bytes(built.read_bytes())   # the other process's database arrives just now
    monkeypatch.setattr(db.shutil, "copyfile", copy_then_build_finishes)
    db.install_bundled_database(target)
    assert sha(target) == digest, "the first-use copy replaced a database another process had just written"
    assert sorted(p.name for p in target.parent.iterdir()) == ["flares.db"]


def test_first_use_in_parallel_processes_gives_one_complete_copy(tmp_path, monkeypatch):
    monkeypatch.delenv("FLARE_RECORD_DB")   # first use only happens at the default location
    target = tmp_path / "fresh_home" / ".flare_record" / "flares.db"
    procs = [subprocess.Popen([sys.executable, "-c", FIRST_USE, str(target)],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(4)]
    results = [p.communicate(timeout=120) for p in procs]
    for p, (out, err) in zip(procs, results):
        assert p.returncode == 0, err
        assert int(out.strip().splitlines()[-1]) > 0
    assert sha(target) == sha(db.BUNDLED_DB_PATH)
    assert sorted(p.name for p in target.parent.iterdir()) == ["flares.db"]


# ---- the LMSAL -> SSW conversion a query makes on a database from an earlier version ----

def legacy_db(path):
    """A database written before SSW was renamed: its SSW rows say LMSAL."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE flares (source TEXT NOT NULL, begin_time TEXT NOT NULL, peak_time TEXT, end_time TEXT, "
                 "goes_class TEXT NOT NULL, goes_family TEXT NOT NULL, goes_magnitude REAL, active_region INTEGER)")
    conn.executemany("INSERT INTO flares VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [
        ("LMSAL", "2024-05-14T02:03:00", "2024-05-14T02:09:00", "2024-05-14T02:19:00", "X1.7", "X", 1.7, 3664),
        ("NOAA", "2024-05-14T02:03:00", "2024-05-14T02:09:00", "2024-05-14T02:19:00", "X1.7", "X", 1.7, 3664)])
    conn.commit()
    conn.close()
    return path


def sources(path):
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return sorted(r[0] for r in conn.execute("SELECT source FROM flares"))
    finally:
        conn.close()


def test_a_query_converts_an_old_database_under_the_lock(tmp_path, monkeypatch):
    path = legacy_db(tmp_path / "old" / "flares.db")
    monkeypatch.setenv("FLARE_RECORD_DB", str(path))
    held = []
    real = _lock.write_lock

    @contextlib.contextmanager
    def watching(*args, **kwargs):
        with real(*args, **kwargs):
            held.append(kwargs.get("timeout"))
            yield
    monkeypatch.setattr(db, "write_lock", watching)
    assert sorted(r["source"] for r in fs.getData()) == ["NOAA", "SSW"]
    assert held == [0]   # it took the lock, without waiting for it
    assert sources(path) == ["NOAA", "SSW"]


def test_a_query_never_converts_while_another_writer_holds_the_file(tmp_path, spawn, monkeypatch):
    # a conversion must not slip in while a build, download or update is working on the file
    path = legacy_db(tmp_path / "old" / "flares.db")
    monkeypatch.setenv("FLARE_RECORD_DB", str(path))
    monkeypatch.setattr(_lock, "LOCK_TIMEOUT", 60)   # a query that waited would take a minute
    digest = sha(path)
    holder = spawn(HOLDER, path)
    started = time.monotonic()
    assert sorted(r["source"] for r in fs.getData()) == ["NOAA", "SSW"]   # still read as SSW
    assert time.monotonic() - started < 5
    assert sha(path) == digest   # not converted while the other writer has it
    holder.finish()
    fs.getData()
    assert sources(path) == ["NOAA", "SSW"]   # converted by the next query once the file is free


def test_an_update_of_an_old_database_does_not_deadlock_on_its_own_lock(tmp_path, fake_ssw_update, short_wait):
    # update_database() holds the lock and converts the database itself; nothing in it takes the lock again
    path = legacy_db(tmp_path / "old" / "flares.db")
    started = time.monotonic()
    assert update_database("SSW", output_path=path) == {"SSW": {"added": 1}}
    assert time.monotonic() - started < 5
    assert sources(path) == ["NOAA", "SSW", "SSW"]


def test_an_ordinary_query_takes_no_lock(existing, monkeypatch):
    path, digest = existing
    monkeypatch.setenv("FLARE_RECORD_DB", str(path))

    def no_lock(*args, **kwargs):
        raise AssertionError("an ordinary query took the write lock")
    monkeypatch.setattr(db, "write_lock", no_lock)
    fs.getData()
    fs.get_database_info()
    assert sha(path) == digest


# ---- the first-use copy on a file system without hard links ----

@pytest.fixture
def no_hard_links(monkeypatch):
    def refuse(source, destination):
        raise PermissionError(errno.EPERM, "Operation not permitted")   # what Linux says on FAT, for example
    monkeypatch.setattr(db.os, "link", refuse)
    monkeypatch.delenv("FLARE_RECORD_DB")


def test_first_use_without_hard_links_still_copies_the_snapshot(no_hard_links):
    target = db.DEFAULT_DB_PATH
    db.install_bundled_database(target)
    assert sha(target) == sha(db.BUNDLED_DB_PATH)
    assert sorted(p.name for p in target.parent.iterdir()) == ["flares.db", "flares.db.lock"]


def test_first_use_on_a_platform_without_os_link(monkeypatch):
    monkeypatch.delattr(db.os, "link")
    target = db.DEFAULT_DB_PATH
    db.install_bundled_database(target)
    assert sha(target) == sha(db.BUNDLED_DB_PATH)


def test_first_use_without_hard_links_never_overwrites_a_database_that_appeared(no_hard_links, existing, monkeypatch):
    built, digest = existing
    target = db.DEFAULT_DB_PATH
    copy = db.shutil.copyfile

    def copy_then_build_finishes(source, destination):
        copy(source, destination)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(built.read_bytes())
    monkeypatch.setattr(db.shutil, "copyfile", copy_then_build_finishes)
    db.install_bundled_database(target)
    assert sha(target) == digest
    assert not [p for p in target.parent.iterdir() if p.name.endswith(".part")]


def test_first_use_without_hard_links_waits_for_a_writer_and_then_explains(no_hard_links, spawn, short_wait):
    target = db.DEFAULT_DB_PATH
    target.parent.mkdir(parents=True)
    spawn(HOLDER, target)
    with pytest.raises(FlareDatabaseError, match="was not copied.*Another flare_record operation|Another flare_record operation.*was not copied"):
        db.install_bundled_database(target)
    assert not target.exists()
    assert not [p for p in target.parent.iterdir() if p.name.endswith(".part")]


def test_a_file_system_without_locks_gives_a_clear_error(no_hard_links, monkeypatch):
    def unsupported(fd):
        raise OSError(errno.ENOLCK, "No locks available")
    monkeypatch.setattr(_lock, "_try_lock", unsupported)
    target = db.DEFAULT_DB_PATH
    with pytest.raises(FlareDatabaseError, match="Can't lock .*No locks available"):
        db.install_bundled_database(target)
    assert not target.exists()


def test_update_on_a_fresh_install_without_hard_links_does_not_deadlock(no_hard_links, fake_ssw_update, short_wait):
    # the first-use copy takes the lock itself here, so update_database() must not be holding it already
    assert update_database("SSW") == {"SSW": {"added": 1}}
    assert has_marker(db.DEFAULT_DB_PATH)

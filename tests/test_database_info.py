"""
Tests for get_database_info(): the metadata kept inside the database and the dataset identifier.

Every test works on a temporary database (FLARE_RECORD_DB is always redirected), and nothing touches
the network: the fetch functions are replaced by fakes, as in test_update.py.
"""

import json
import re
import shutil
import sqlite3
import warnings
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

import flare_record as fs
from flare_record import db, metadata, update
from flare_record.setup import build_database

NCEI_HEADER = "time,start_time,end_time,flare_id,xrsb_irrad,flare_class,active_region\n"
TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")


def ssw(start, peak, stop, cls, position="N10E10( 3664 )"):
    return {"event_start": start, "event_peak": peak, "event_stop": stop,
            "event_GOES": cls, "event_position": position}


def noaa_line(begin, peak, end, cls, region):
    return f"3000       {begin}   {peak}      {end}  G16  5   XRA  1-8A      {cls}    1.4E-01   {region}\n"


@pytest.fixture(autouse=True)
def never_the_real_database(tmp_path_factory, monkeypatch):
    # whatever a test forgets to set, it must not reach ~/.flare_record
    monkeypatch.setenv("FLARE_RECORD_DB", str(tmp_path_factory.mktemp("guard") / "none.db"))
    monkeypatch.setattr(db, "DEFAULT_DB_PATH", tmp_path_factory.mktemp("home") / "flares.db")


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    events = tmp_path / "events.json"
    events.write_text(json.dumps([
        ssw("2024/05/14 02:03:00", "02:09:00", "02:19:00", "X1.7"),
        ssw("2024/05/14 12:40:00", "12:55:00", "13:05:00", "X1.2"),
    ]))
    noaa = tmp_path / "noaa"
    noaa.mkdir()
    (noaa / "20240514events.txt").write_text(
        noaa_line("0203", "0209", "0219", "X1.7", 3664) + noaa_line("1240", "1255", "1305", "X1.2", 3664))
    (noaa / "20240515events.txt").write_text(noaa_line("0100", "0110", "0120", "M1.0", 3664))
    ncei = tmp_path / "ncei.csv"
    ncei.write_text(NCEI_HEADER +
                    "2024-05-14 02:09:00,2024-05-14 02:03:00,2024-05-14 02:19:00,1,1e-4,X1.7,3664\n")
    path = build_database(events, noaa, tmp_path / "flares.db", ncei_csv_path=ncei)
    monkeypatch.setenv("FLARE_RECORD_DB", str(path))
    return path


def sql(path, query, *args):
    conn = sqlite3.connect(str(path))
    try:
        with conn:
            return conn.execute(query, args).fetchall()
    finally:
        conn.close()


def dump(path):
    return sql(path, "SELECT * FROM flares ORDER BY source, begin_time, peak_time, goes_class")


def strip_metadata(path):
    sql(path, "DROP TABLE flare_record_meta")


def fake_updates(monkeypatch, noaa_rows=None, fail=()):
    """Replaces the fetchers; NOAA gets one new day of reports, unless noaa_rows says otherwise."""
    def fetch_noaa(first, last, directory):
        if "NOAA" in fail:
            raise OSError("ftp down")
        if noaa_rows is None:
            return set(), None
        # a complete run: every day up to the last one given has a report (the DB's own two days, then no flares)
        reports = {"20240514": noaa_line("0203", "0209", "0219", "X1.7", 3664) + noaa_line("1240", "1255", "1305", "X1.2", 3664),
                   "20240515": noaa_line("0100", "0110", "0120", "M1.0", 3664)}
        reports.update(noaa_rows)
        got = set()
        for n in range((datetime.strptime(max(reports), "%Y%m%d").date() - first).days + 1):
            day = (first + timedelta(n)).strftime("%Y%m%d")
            Path(directory, f"{day}events.txt").write_text(reports.get(day, ":Product: no events\n"))
            got.add(day)
        return got, None
    monkeypatch.setattr(update, "_fetch_noaa", fetch_noaa)
    monkeypatch.setattr(update, "_fetch_ssw", lambda cutoff: [])
    monkeypatch.setattr(update, "_fetch_ncei", lambda directory: (_ for _ in ()).throw(OSError("ncei down")))


# --- what it reports ---------------------------------------------------------------------

def test_reports_version_counts_and_event_range(db_path):
    info = fs.get_database_info()
    assert info["package_version"] == fs.__version__ == "1.0.0"
    assert info["total_records"] == 6
    assert info["sources"] == {
        "SSW": {"records": 2, "last_updated": info["sources"]["SSW"]["last_updated"],
                "earliest_event": "2024-05-14T02:03:00", "latest_event": "2024-05-14T12:40:00"},
        "NOAA": {"records": 3, "last_updated": info["sources"]["NOAA"]["last_updated"],
                 "earliest_event": "2024-05-14T02:03:00", "latest_event": "2024-05-15T01:00:00"},
        "NCEI": {"records": 1, "last_updated": info["sources"]["NCEI"]["last_updated"],
                 "earliest_event": "2024-05-14T02:03:00", "latest_event": "2024-05-14T02:03:00"},
    }
    assert re.fullmatch(r"[0-9a-f]{64}", info["dataset_id"])


def test_a_build_records_the_snapshot_date_and_each_sources_load_time(db_path):
    info = fs.get_database_info()
    assert TIMESTAMP.fullmatch(info["snapshot_date"])
    for source in info["sources"].values():
        assert TIMESTAMP.fullmatch(source["last_updated"])


def test_the_function_is_public():
    assert "get_database_info" in fs.__all__


def test_asking_changes_nothing_in_the_database(db_path):
    before = (dump(db_path), sql(db_path, "SELECT * FROM flare_record_meta ORDER BY key"))
    fs.get_database_info()
    assert (dump(db_path), sql(db_path, "SELECT * FROM flare_record_meta ORDER BY key")) == before


# --- updates -----------------------------------------------------------------------------

def test_updating_one_source_stamps_only_that_source(db_path, monkeypatch):
    sql(db_path, "UPDATE flare_record_meta SET value = '2000-01-01T00:00:00Z' WHERE key LIKE 'last_updated.%'")
    sql(db_path, "UPDATE flare_record_meta SET value = '1999-01-01T00:00:00Z' WHERE key = 'snapshot_date'")
    fake_updates(monkeypatch)
    assert fs.update_database("NOAA") == {"NOAA": {"added": 0}}
    info = fs.get_database_info()
    assert info["sources"]["NOAA"]["last_updated"] != "2000-01-01T00:00:00Z"
    assert TIMESTAMP.fullmatch(info["sources"]["NOAA"]["last_updated"])
    assert info["sources"]["SSW"]["last_updated"] == "2000-01-01T00:00:00Z"
    assert info["sources"]["NCEI"]["last_updated"] == "2000-01-01T00:00:00Z"
    assert info["snapshot_date"] == "1999-01-01T00:00:00Z"   # the original build date is kept


def test_a_failed_update_keeps_the_previous_timestamp(db_path, monkeypatch):
    sql(db_path, "UPDATE flare_record_meta SET value = '2000-01-01T00:00:00Z' WHERE key = 'last_updated.NOAA'")
    fake_updates(monkeypatch, fail=("NOAA",))
    result = fs.update_database(["NOAA", "NCEI"])
    assert "error" in result["NOAA"] and "error" in result["NCEI"]
    info = fs.get_database_info()
    assert info["sources"]["NOAA"]["last_updated"] == "2000-01-01T00:00:00Z"


def test_a_failure_after_the_rows_changed_rolls_the_stamp_back_too(db_path, monkeypatch):
    # the update itself finishes, then stamping it fails: neither the rows nor the stamp may stay
    sql(db_path, "UPDATE flare_record_meta SET value = '2000-01-01T00:00:00Z' WHERE key = 'last_updated.NOAA'")
    fake_updates(monkeypatch, noaa_rows={"20240516": noaa_line("0300", "0310", "0320", "C5.0", 3665)})
    before = dump(db_path)

    def broken(conn, source):
        raise sqlite3.OperationalError("disk full")
    with monkeypatch.context() as patch:
        patch.setattr(metadata, "record_update", broken)
        assert "error" in fs.update_database("NOAA")["NOAA"]
    assert dump(db_path) == before
    assert fs.get_database_info()["sources"]["NOAA"]["last_updated"] == "2000-01-01T00:00:00Z"


def test_a_successful_update_that_adds_nothing_still_stamps_and_keeps_the_identifier(db_path, monkeypatch):
    sql(db_path, "UPDATE flare_record_meta SET value = '2000-01-01T00:00:00Z' WHERE key = 'last_updated.NOAA'")
    before = fs.get_database_info()
    fake_updates(monkeypatch)
    assert fs.update_database("NOAA") == {"NOAA": {"added": 0}}
    after = fs.get_database_info()
    assert after["sources"]["NOAA"]["last_updated"] != "2000-01-01T00:00:00Z"
    assert after["dataset_id"] == before["dataset_id"]
    assert after["total_records"] == before["total_records"]


def test_an_update_that_adds_a_flare_changes_the_identifier_and_counts(db_path, monkeypatch):
    before = fs.get_database_info()
    fake_updates(monkeypatch, noaa_rows={"20240516": noaa_line("0300", "0310", "0320", "C5.0", 3665)})
    assert fs.update_database("NOAA") == {"NOAA": {"added": 1}}
    after = fs.get_database_info()
    assert after["dataset_id"] != before["dataset_id"]
    assert after["total_records"] == before["total_records"] + 1
    assert after["sources"]["NOAA"]["latest_event"] == "2024-05-16T03:00:00"


# --- the dataset identifier ----------------------------------------------------------------

def test_identical_records_give_identical_identifiers(db_path, tmp_path, monkeypatch):
    first = fs.get_database_info()["dataset_id"]
    # the same flares inserted in another order, with other rowids and other metadata
    other = tmp_path / "other.db"
    shutil.copyfile(db_path, other)
    rows = dump(other)
    sql(other, "DELETE FROM flares")
    sql(other, "UPDATE flare_record_meta SET value = '1990-01-01T00:00:00Z'")
    conn = sqlite3.connect(str(other))
    with conn:
        conn.executemany("INSERT INTO flares VALUES (?,?,?,?,?,?,?,?,?)", reversed(rows))
    conn.close()
    monkeypatch.setenv("FLARE_RECORD_DB", str(other))
    assert fs.get_database_info()["dataset_id"] == first


def test_metadata_timestamps_do_not_affect_the_identifier(db_path):
    first = fs.get_database_info()["dataset_id"]
    sql(db_path, "UPDATE flare_record_meta SET value = '1990-01-01T00:00:00Z'")
    assert fs.get_database_info()["dataset_id"] == first
    strip_metadata(db_path)
    assert fs.get_database_info()["dataset_id"] == first


@pytest.mark.parametrize("change", [
    "UPDATE flares SET goes_class = 'X1.8', goes_magnitude = 1.8 WHERE source = 'SSW' AND peak_time LIKE '%02:09%'",
    "UPDATE flares SET active_region = 3999 WHERE source = 'NOAA' AND begin_time LIKE '%01:00%'",
    "UPDATE flares SET end_time = NULL WHERE source = 'NCEI'",
    "UPDATE flares SET position = 'S01W02' WHERE source = 'SSW' AND begin_time LIKE '%02:03%'",
    "UPDATE flares SET source = 'NOAA' WHERE source = 'NCEI'",
])
def test_correcting_a_record_changes_the_identifier(db_path, change):
    before = fs.get_database_info()["dataset_id"]
    sql(db_path, change)
    assert fs.get_database_info()["dataset_id"] != before


def test_a_repeated_record_counts(db_path):
    before = fs.get_database_info()
    sql(db_path, "INSERT INTO flares SELECT * FROM flares WHERE source = 'NCEI'")
    after = fs.get_database_info()
    assert after["total_records"] == before["total_records"] + 1
    assert after["dataset_id"] != before["dataset_id"]


# --- older and partial databases -------------------------------------------------------------

def test_a_database_without_metadata_reports_none_not_invented_dates(db_path):
    strip_metadata(db_path)
    info = fs.get_database_info()
    assert info["snapshot_date"] is None
    assert [s["last_updated"] for s in info["sources"].values()] == [None, None, None]
    assert info["total_records"] == 6 and info["sources"]["NOAA"]["records"] == 3


def test_updating_a_database_without_metadata_stamps_the_source_but_not_the_snapshot(db_path, monkeypatch):
    strip_metadata(db_path)
    fake_updates(monkeypatch)
    fs.update_database("NOAA")
    info = fs.get_database_info()
    assert info["snapshot_date"] is None
    assert TIMESTAMP.fullmatch(info["sources"]["NOAA"]["last_updated"])
    assert info["sources"]["SSW"]["last_updated"] is None


def test_a_database_from_before_positions_were_stored(db_path):
    with_position = fs.get_database_info()["dataset_id"]
    sql(db_path, "UPDATE flares SET position = NULL")
    nulls = fs.get_database_info()["dataset_id"]
    conn = sqlite3.connect(str(db_path))
    with conn:
        conn.execute("ALTER TABLE flares RENAME TO new_flares")
        conn.execute("CREATE TABLE flares AS SELECT source, begin_time, peak_time, end_time, goes_class, "
                     "goes_family, goes_magnitude, active_region FROM new_flares")
        conn.execute("DROP TABLE new_flares")
    conn.close()
    assert with_position != nulls
    assert fs.get_database_info()["dataset_id"] == nulls   # no column reads as all null


def test_a_database_still_naming_ssw_lmsal(db_path, monkeypatch):
    expected = fs.get_database_info()
    sql(db_path, "UPDATE flares SET source = 'LMSAL' WHERE source = 'SSW'")
    # as if the file could not be converted (read-only): the old name must still be reported as SSW
    monkeypatch.setattr(db, "migrate_source_names", lambda path: (_ for _ in ()).throw(sqlite3.OperationalError("readonly")))
    info = fs.get_database_info()
    assert info["sources"]["SSW"] == expected["sources"]["SSW"]
    assert info["dataset_id"] == expected["dataset_id"]
    assert sql(db_path, "SELECT COUNT(*) FROM flares WHERE source = 'LMSAL'") == [(2,)]   # left as it was


def test_a_database_with_only_some_sources(db_path):
    sql(db_path, "DELETE FROM flares WHERE source != 'NOAA'")
    info = fs.get_database_info()
    assert info["total_records"] == 3
    assert info["sources"]["SSW"] == {"records": 0, "last_updated": info["sources"]["SSW"]["last_updated"],
                                      "earliest_event": None, "latest_event": None}
    assert info["sources"]["NOAA"]["records"] == 3
    assert list(info["sources"]) == ["SSW", "NOAA", "NCEI"]


def test_a_database_loaded_from_two_sources_has_no_stamp_for_the_third(tmp_path, monkeypatch):
    events = tmp_path / "events.json"
    events.write_text(json.dumps([ssw("2024/05/14 02:03:00", "02:09:00", "02:19:00", "X1.7")]))
    noaa = tmp_path / "noaa"
    noaa.mkdir()
    (noaa / "20240514events.txt").write_text(noaa_line("0203", "0209", "0219", "X1.7", 3664))
    monkeypatch.setenv("FLARE_RECORD_DB", str(build_database(events, noaa, tmp_path / "two.db")))
    info = fs.get_database_info()
    assert info["sources"]["NCEI"]["last_updated"] is None and info["sources"]["NCEI"]["records"] == 0
    assert TIMESTAMP.fullmatch(info["sources"]["SSW"]["last_updated"])


def test_a_read_only_database_can_be_described(db_path):
    db_path.chmod(0o444)
    try:
        assert fs.get_database_info()["total_records"] == 6
    finally:
        db_path.chmod(0o644)


# --- paths, copies, sessions ---------------------------------------------------------------

def test_metadata_follows_a_copy_of_the_file(db_path, tmp_path, monkeypatch):
    original = fs.get_database_info()
    copy = tmp_path / "elsewhere" / "copy.db"
    copy.parent.mkdir()
    shutil.copyfile(db_path, copy)
    monkeypatch.setenv("FLARE_RECORD_DB", str(copy))   # a custom location
    assert fs.get_database_info() == original


def test_metadata_survives_a_new_python_session(db_path):
    import subprocess, sys, os
    here = fs.get_database_info()
    out = subprocess.run([sys.executable, "-c", "import json, flare_record as fs; print(json.dumps(fs.get_database_info()))"],
                         capture_output=True, text=True, check=True, env=dict(os.environ)).stdout
    assert json.loads(out) == here


# --- nothing else changes --------------------------------------------------------------------

def test_getdata_returns_the_same_with_or_without_metadata(db_path):
    with_meta = fs.getData(source="SSW")
    everything = fs.getData()
    strip_metadata(db_path)
    assert fs.getData(source="SSW") == with_meta
    assert fs.getData() == everything
    assert set(with_meta[0]) == {"source", "begin_time", "peak_time", "end_time", "goes_class", "active_region"}


def test_building_and_updating_leave_the_flare_rows_as_they_were(db_path, monkeypatch):
    before = dump(db_path)
    fake_updates(monkeypatch)
    fs.update_database(["NOAA", "SSW"])
    fs.get_database_info()
    assert dump(db_path) == before


# --- the database that ships with the package -----------------------------------------------

@pytest.fixture
def bundled_copy(tmp_path, monkeypatch):
    path = tmp_path / "bundled.db"
    shutil.copyfile(db.BUNDLED_DB_PATH, path)
    monkeypatch.setenv("FLARE_RECORD_DB", str(path))
    return path


def test_the_shipped_snapshot_reports_its_build_date_and_all_three_sources(bundled_copy):
    info = fs.get_database_info()
    assert info["snapshot_date"] == "2026-11-17"
    assert info["total_records"] == sum(s["records"] for s in info["sources"].values()) == 189556
    assert all(s["records"] > 0 and s["earliest_event"] and s["latest_event"] for s in info["sources"].values())
    # when each source was last brought up to date is not on record for it, so it is not made up
    assert [s["last_updated"] for s in info["sources"].values()] == [None, None, None]


def test_the_shipped_snapshot_has_a_fixed_identifier(bundled_copy):
    # the records of the snapshot never change within a release; a different value means they did
    assert fs.get_database_info()["dataset_id"] == "e76d1fc51f5d25a1747f91de287573ee41f79e8310c9be4b0da1a4262fa59a95"


def test_describing_the_snapshot_does_not_change_it(bundled_copy):
    fs.get_database_info()
    assert sql(bundled_copy, "SELECT COUNT(*) FROM flares")[0][0] == 189556


# --- partial updates --------------------------------------------------------------------------

OLD = "2000-01-01T00:00:00Z"


def old_stamps(db_path):
    sql(db_path, f"UPDATE flare_record_meta SET value = '{OLD}' WHERE key LIKE 'last_updated.%'")


def test_a_noaa_download_that_stopped_early_keeps_its_flares_but_not_a_new_stamp(db_path, monkeypatch):
    old_stamps(db_path)
    day = noaa_line("0300", "0310", "0320", "C5.0", 3665)

    def interrupted(first, last, directory):
        Path(directory, "20240516events.txt").write_text(day)
        return {"20240516"}, "stopped at 20240517 (timed out)"
    monkeypatch.setattr(update, "_fetch_noaa", interrupted)
    with pytest.warns(UserWarning, match="NOAA update was partial.*20240517.*not advanced"):
        result = fs.update_database("NOAA")
    assert result == {"NOAA": {"added": 1}}                               # what arrived is kept; same shape as ever
    info = fs.get_database_info()
    assert info["sources"]["NOAA"]["last_updated"] == OLD
    assert info["sources"]["NOAA"]["records"] == 4


def test_the_next_complete_noaa_update_advances_the_stamp(db_path, monkeypatch):
    old_stamps(db_path)
    monkeypatch.setattr(update, "_fetch_noaa", lambda first, last, directory: (set(), "stopped at 20240516 (timed out)"))
    with pytest.warns(UserWarning):
        fs.update_database("NOAA")
    assert fs.get_database_info()["sources"]["NOAA"]["last_updated"] == OLD
    monkeypatch.setattr(update, "_fetch_noaa", lambda first, last, directory: (set(), None))
    assert fs.update_database("NOAA") == {"NOAA": {"added": 0}}
    assert TIMESTAMP.fullmatch(fs.get_database_info()["sources"]["NOAA"]["last_updated"])


def snapshots(events, failed):
    fetched = update._Fetched(events)
    fetched.failed = failed
    return fetched


NEW_SSW = {"event_id": "gev_1", "event_start": "2024/05/20 01:00:00", "event_peak": "01:10:00",
           "event_stop": "01:20:00", "event_GOES": "M2.0", "event_position": "N10E10( 3670 )", "seen_in_dates": ["u"]}


def test_ssw_with_missing_snapshots_keeps_its_flares_but_not_a_new_stamp(db_path, monkeypatch):
    old_stamps(db_path)
    monkeypatch.setattr(update, "_fetch_ssw", lambda cutoff: snapshots([NEW_SSW], failed=3))
    with pytest.warns(UserWarning, match="3 SSW snapshots could not be downloaded"):
        assert fs.update_database("SSW") == {"SSW": {"added": 1}}
    assert fs.get_database_info()["sources"]["SSW"]["last_updated"] == OLD


def test_ssw_with_missing_snapshots_and_nothing_new_is_still_partial(db_path, monkeypatch):
    old_stamps(db_path)
    monkeypatch.setattr(update, "_fetch_ssw", lambda cutoff: snapshots([], failed=1))
    with pytest.warns(UserWarning, match="1 SSW snapshots"):
        assert fs.update_database("SSW") == {"SSW": {"added": 0}}
    assert fs.get_database_info()["sources"]["SSW"]["last_updated"] == OLD


def test_ssw_complete_with_nothing_new_advances_the_stamp(db_path, monkeypatch):
    old_stamps(db_path)
    monkeypatch.setattr(update, "_fetch_ssw", lambda cutoff: snapshots([], failed=0))
    assert fs.update_database("SSW") == {"SSW": {"added": 0}}
    assert TIMESTAMP.fullmatch(fs.get_database_info()["sources"]["SSW"]["last_updated"])


def test_ssw_complete_with_new_flares_advances_the_stamp(db_path, monkeypatch):
    old_stamps(db_path)
    monkeypatch.setattr(update, "_fetch_ssw", lambda cutoff: snapshots([NEW_SSW], failed=0))
    assert fs.update_database("SSW") == {"SSW": {"added": 1}}
    assert fs.get_database_info()["sources"]["SSW"]["last_updated"] != OLD


def test_one_partial_source_does_not_hold_back_the_others(db_path, monkeypatch):
    old_stamps(db_path)
    monkeypatch.setattr(update, "_fetch_noaa", lambda first, last, directory: (set(), "stopped at 20240516 (x)"))
    monkeypatch.setattr(update, "_fetch_ssw", lambda cutoff: snapshots([], failed=0))
    with pytest.warns(UserWarning):
        fs.update_database(["NOAA", "SSW"])
    sources = fs.get_database_info()["sources"]
    assert sources["NOAA"]["last_updated"] == OLD and sources["SSW"]["last_updated"] != OLD


def test_the_command_reports_a_partial_update(db_path, monkeypatch, capsys):
    monkeypatch.setattr(update, "_fetch_noaa", lambda first, last, directory: (set(), "stopped at 20240516 (x)"))
    with pytest.warns(UserWarning):
        update._update_cli(["--source", "noaa"])   # partial is a warning, not a failure: no SystemExit
    out = capsys.readouterr().out
    assert "PARTIAL: NOAA update was partial (NOAA stopped at 20240516 (x))" in out and "NOAA: +0 flares" in out


# --- one consistent read ----------------------------------------------------------------------

@pytest.mark.parametrize("mode", ["delete", "wal"])
def test_info_comes_from_one_snapshot_even_if_an_update_commits_meanwhile(db_path, monkeypatch, mode):
    sql(db_path, f"PRAGMA journal_mode={mode}")
    expected = fs.get_database_info()
    original = metadata.compute_dataset_id
    outcome = {}

    def with_a_writer(conn):
        # after the metadata and counts were read, before the identifier: another process tries to commit
        other = sqlite3.connect(str(db_path), timeout=0.2)
        try:
            with other:
                other.execute("INSERT INTO flares SELECT * FROM flares WHERE source = 'NCEI'")
                other.execute("UPDATE flare_record_meta SET value = '2030-01-01T00:00:00Z' WHERE key = 'snapshot_date'")
            outcome["committed"] = True
        except sqlite3.OperationalError:
            outcome["committed"] = False   # rollback-journal mode: the writer must wait for the reader
        finally:
            other.close()
        return original(conn)
    monkeypatch.setattr(metadata, "compute_dataset_id", with_a_writer)
    info = fs.get_database_info()
    assert info == expected                       # not a mixture of before and after
    assert outcome["committed"] == (mode == "wal")


# --- NOAA overlap window and gaps ---------------------------------------------------------------

NO_EVENTS = ":Product: 20240520events.txt\n:Created: 2024 May 21 0030 UTC\n#  Event  Begin    Max       End  Obs  Q  Type  Loc/Frq   Particulars       Reg#\n"
DAY14 = noaa_line("0203", "0209", "0219", "X1.7", 3664) + noaa_line("1240", "1255", "1305", "X1.2", 3664)
DAY15 = noaa_line("0100", "0110", "0120", "M1.0", 3664)


def noaa_feed(monkeypatch, today, overrides=None):
    """NOAA as it is on `today`: the database's own two days, then reports with no flares for every other
    day up to `today`; overrides[date] replaces a day's text, and None means that report is unavailable."""
    class Today(date):
        @classmethod
        def today(cls):
            return today
    monkeypatch.setattr(update, "date", Today)
    reports = {date(2024, 5, 14): DAY14, date(2024, 5, 15): DAY15}
    reports.update(overrides or {})
    asked = []

    def fetch(first, last, directory):
        asked.append((first, last))
        got = set()
        for n in range((last - first).days + 1):
            day = first + timedelta(n)
            text = reports.get(day, NO_EVENTS)
            if text is not None:
                Path(directory, f"{day:%Y%m%d}events.txt").write_text(text)
                got.add(f"{day:%Y%m%d}")
        return got, None
    monkeypatch.setattr(update, "_fetch_noaa", fetch)
    return reports, asked


def noaa_days(path):
    return sql(path, "SELECT substr(begin_time, 1, 10), goes_class FROM flares WHERE source = 'NOAA' ORDER BY begin_time")


TODAY = date(2024, 5, 25)


def test_the_overlap_is_a_named_constant_of_14_days_and_the_update_starts_there(db_path, monkeypatch):
    assert update.NOAA_OVERLAP_DAYS == 14
    reports, asked = noaa_feed(monkeypatch, TODAY)
    assert fs.update_database("NOAA") == {"NOAA": {"added": 0}}
    assert asked == [(date(2024, 5, 15) - timedelta(days=14), date(2024, 5, 24))]   # newest NOAA flare: 15 May


def test_a_missing_middle_day_is_flagged_then_recovered(db_path, monkeypatch):
    old_stamps(db_path)
    reports, asked = noaa_feed(monkeypatch, TODAY, {date(2024, 5, 20): noaa_line("0100", "0110", "0120", "C1.0", 3001),
                                                    date(2024, 5, 21): None,
                                                    date(2024, 5, 22): noaa_line("0200", "0210", "0220", "C2.0", 3002)})
    with pytest.warns(UserWarning, match=r"NOAA update was partial \(no NOAA report for 2024-05-21 although later days"):
        assert fs.update_database("NOAA") == {"NOAA": {"added": 2}}
    assert [d for d, _ in noaa_days(db_path)].count("2024-05-21") == 0       # the flares that did arrive are kept
    assert "2024-05-22" in [d for d, _ in noaa_days(db_path)]
    assert fs.get_database_info()["sources"]["NOAA"]["last_updated"] == OLD   # not advanced

    reports[date(2024, 5, 21)] = noaa_line("0300", "0310", "0320", "C3.0", 3003)   # NOAA publishes it
    with warnings.catch_warnings():
        warnings.simplefilter("error")                                        # complete now: no warning at all
        assert fs.update_database("NOAA") == {"NOAA": {"added": 1}}
    assert "2024-05-21" in [d for d, _ in noaa_days(db_path)]                 # although the 22nd was already stored
    assert asked[-1][0] == date(2024, 5, 22) - timedelta(days=14)
    assert TIMESTAMP.fullmatch(fs.get_database_info()["sources"]["NOAA"]["last_updated"])


def test_a_report_with_no_flares_is_not_a_missing_report(db_path, monkeypatch):
    old_stamps(db_path)
    sql(db_path, "INSERT INTO flares VALUES ('NOAA', '2024-05-21T05:00:00', NULL, NULL, 'C9.0', 'C', 9.0, NULL, NULL)")
    noaa_feed(monkeypatch, TODAY, {date(2024, 5, 21): NO_EVENTS, date(2024, 5, 22): noaa_line("0200", "0210", "0220", "C2.0", 3002)})
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        fs.update_database("NOAA")
    assert "2024-05-21" not in [d for d, _ in noaa_days(db_path)]   # a complete report that lists nothing replaces the day
    assert fs.get_database_info()["sources"]["NOAA"]["last_updated"] != OLD


def test_an_unavailable_report_leaves_that_days_records_alone(db_path, monkeypatch):
    sql(db_path, "INSERT INTO flares VALUES ('NOAA', '2024-05-21T05:00:00', NULL, NULL, 'C9.0', 'C', 9.0, NULL, NULL)")
    noaa_feed(monkeypatch, TODAY, {date(2024, 5, 21): None, date(2024, 5, 22): noaa_line("0200", "0210", "0220", "C2.0", 3002)})
    with pytest.warns(UserWarning, match="2024-05-21"):
        fs.update_database("NOAA")
    assert ("2024-05-21", "C9.0") in noaa_days(db_path)


def test_days_after_the_last_report_are_not_a_gap(db_path, monkeypatch):
    old_stamps(db_path)
    noaa_feed(monkeypatch, TODAY, {date(2024, 5, d): None for d in (23, 24)})   # not published yet
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        fs.update_database("NOAA")
    assert fs.get_database_info()["sources"]["NOAA"]["last_updated"] != OLD


def test_repeating_an_update_adds_no_duplicates(db_path, monkeypatch):
    noaa_feed(monkeypatch, TODAY, {date(2024, 5, 20): noaa_line("0100", "0110", "0120", "C1.0", 3001)})
    fs.update_database("NOAA")
    first = sorted(dump(db_path))
    for _ in range(2):
        assert fs.update_database("NOAA") == {"NOAA": {"added": 0}}
    assert sorted(dump(db_path)) == first


def test_a_corrected_report_inside_the_window_replaces_the_old_rows(db_path, monkeypatch):
    reports, _ = noaa_feed(monkeypatch, TODAY, {date(2024, 5, 18): noaa_line("0100", "0110", "0120", "C1.0", 3001),
                                                date(2024, 5, 22): noaa_line("0200", "0210", "0220", "C2.0", 3002)})
    fs.update_database("NOAA")
    assert ("2024-05-18", "C1.0") in noaa_days(db_path)
    reports[date(2024, 5, 18)] = noaa_line("0100", "0110", "0125", "M1.5", 3001)   # NOAA revises an older day
    assert fs.update_database("NOAA") == {"NOAA": {"added": 0}}
    days = noaa_days(db_path)
    assert ("2024-05-18", "M1.5") in days and ("2024-05-18", "C1.0") not in days
    assert len(days) == len(set(days))


def test_the_window_reaches_back_across_a_year_end_and_a_gap_there_is_flagged(tmp_path, monkeypatch):
    events = tmp_path / "events.json"
    events.write_text(json.dumps([ssw("2025/01/05 01:00:00", "01:10:00", "01:20:00", "C1.0")]))
    noaa = tmp_path / "noaa"
    noaa.mkdir()
    (noaa / "20250105events.txt").write_text(noaa_line("0100", "0110", "0120", "C1.0", 3001))
    path = build_database(events, noaa, tmp_path / "ny.db")
    monkeypatch.setenv("FLARE_RECORD_DB", str(path))
    old_stamps(path)

    class Today(date):
        @classmethod
        def today(cls):
            return date(2025, 1, 10)
    monkeypatch.setattr(update, "date", Today)
    asked = []

    def fetch(first, last, directory):
        asked.append((first, last))
        got = set()
        for n in range((last - first).days + 1):
            day = first + timedelta(n)
            if day != date(2024, 12, 31):                      # the one report that is unavailable
                Path(directory, f"{day:%Y%m%d}events.txt").write_text(
                    noaa_line("0100", "0110", "0120", "C1.0", 3001) if day == date(2025, 1, 5) else NO_EVENTS)
                got.add(f"{day:%Y%m%d}")
        return got, None
    monkeypatch.setattr(update, "_fetch_noaa", fetch)
    with pytest.warns(UserWarning, match="2024-12-31"):
        fs.update_database("NOAA")
    assert asked == [(date(2024, 12, 22), date(2025, 1, 9))]
    assert fs.get_database_info()["sources"]["NOAA"]["last_updated"] == OLD

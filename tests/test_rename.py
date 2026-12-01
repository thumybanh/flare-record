"""
Tests for the LMSAL -> SSW rename: the old name keeps working, and databases made by earlier builds are converted
without losing or doubling a record.
"""

import os
import sqlite3
from collections import Counter

import pytest

import flare_record as fs
from flare_record import update
from flare_record.db import migrate_source_names

COLUMNS = ["source", "begin_time", "peak_time", "end_time", "goes_class", "goes_family", "goes_magnitude",
           "active_region", "position"]


def row(source, begin="2024-05-14T02:03:00", cls="X1.7", end="2024-05-14T02:19:00", region=3664, position="N10E10"):
    return (source, begin, "2024-05-14T02:09:00", end, cls, cls[0], float(cls[1:]), region, position)


def make_db(path, rows, with_position=True):
    columns = COLUMNS if with_position else COLUMNS[:-1]
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE flares (source TEXT NOT NULL, begin_time TEXT NOT NULL, peak_time TEXT, end_time TEXT, "
                 "goes_class TEXT NOT NULL, goes_family TEXT NOT NULL, goes_magnitude REAL, active_region INTEGER"
                 + (", position TEXT)" if with_position else ")"))
    conn.execute("CREATE INDEX idx_source ON flares(source)")
    conn.executemany(f"INSERT INTO flares ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
                     [r[:len(columns)] for r in rows])
    conn.commit()
    conn.close()
    return path


def contents(path):
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return conn.execute("SELECT * FROM flares ORDER BY rowid").fetchall()
    finally:
        conn.close()


def renamed(rows):
    return [("SSW",) + tuple(r[1:]) if r[0] == "LMSAL" else tuple(r) for r in rows]


OLD_ROWS = [row("LMSAL"),
            row("NOAA", position=None),
            row("LMSAL", begin="2024-05-14T12:40:00", cls="X1.2", region=None, position=None),
            row("NCEI", cls="X1.6", position=None),
            row("LMSAL", begin="2002-09-26T11:40:00", cls="C1.0", end=None)]


@pytest.fixture
def use(monkeypatch):
    def point_at(path):
        monkeypatch.setenv("FLARE_RECORD_DB", str(path))
        return path
    return point_at


# --- the old name still works ------------------------------------------------

@pytest.mark.parametrize("source", ["LMSAL", "lmsal", " Lmsal ", ["LMSAL"], ["lmsal", "SSW"], ("ssw",)])
def test_get_data_accepts_the_old_name_and_returns_ssw(tmp_path, use, source):
    use(make_db(tmp_path / "db", renamed(OLD_ROWS)))
    found = fs.getData(source=source)
    assert found == fs.getData(source="SSW") and len(found) == 3
    assert {r["source"] for r in found} == {"SSW"}


def test_old_name_combines_with_other_sources(tmp_path, use):
    use(make_db(tmp_path / "db", renamed(OLD_ROWS)))
    assert Counter(r["source"] for r in fs.getData(source=["LMSAL", "NOAA"])) == {"SSW": 3, "NOAA": 1}


def test_error_message_offers_only_the_current_names(tmp_path, use):
    use(make_db(tmp_path / "db", renamed(OLD_ROWS)))
    with pytest.raises(ValueError, match=r"\['NCEI', 'NOAA', 'SSW'\]"):
        fs.getData(source="GOES")


@pytest.mark.parametrize("sources", ["lmsal", "LMSAL", ["LMSAL"], ["lmsal", "ssw"]])
def test_update_accepts_the_old_name_and_reports_ssw(tmp_path, use, monkeypatch, sources):
    use(make_db(tmp_path / "db", renamed(OLD_ROWS)))
    asked = []
    monkeypatch.setattr(update, "_fetch_ssw", lambda cutoff: asked.append(cutoff) or [])
    assert fs.update_database(sources) == {"SSW": {"added": 0}}
    assert len(asked) == 1   # naming both does not update twice


def test_since_works_with_the_old_name(tmp_path, use, monkeypatch):
    use(make_db(tmp_path / "db", renamed(OLD_ROWS)))
    asked = []
    monkeypatch.setattr(update, "_fetch_ssw", lambda cutoff: asked.append(cutoff) or [])
    fs.update_database("LMSAL", since="20240101")
    assert asked == ["20240101"]


@pytest.mark.parametrize("typed", ["lmsal", "LMSAL", "ssw"])
def test_cli_accepts_the_old_name(tmp_path, use, monkeypatch, capsys, typed):
    use(make_db(tmp_path / "db", renamed(OLD_ROWS)))
    monkeypatch.setattr(update, "_fetch_ssw", lambda cutoff: [])
    update._update_cli(["--source", typed])
    assert "SSW: +0 flares" in capsys.readouterr().out


# --- converting an existing database ----------------------------------------

@pytest.mark.parametrize("with_position", [True, False])
def test_migration_changes_only_the_name_and_keeps_every_record(tmp_path, with_position):
    path = make_db(tmp_path / "db", OLD_ROWS, with_position)
    before = contents(path)
    assert migrate_source_names(path) == (3, 0)
    assert contents(path) == renamed(before)   # same rows, same order, every other value untouched


def test_first_query_converts_the_database_and_says_so_once(tmp_path, use, capsys):
    path = use(make_db(tmp_path / "db", OLD_ROWS, with_position=False))
    assert Counter(r["source"] for r in fs.getData()) == {"SSW": 3, "NOAA": 1, "NCEI": 1}
    assert "Renamed 3 LMSAL flares to SSW" in capsys.readouterr().out
    assert len(fs.getData(source="lmsal")) == 3
    assert capsys.readouterr().out == ""
    assert "LMSAL" not in {r[0] for r in contents(path)}


def test_running_the_migration_again_changes_nothing(tmp_path):
    path = make_db(tmp_path / "db", OLD_ROWS)
    migrate_source_names(path)
    once = path.read_bytes()
    assert migrate_source_names(path) == (0, 0)
    assert migrate_source_names(path) == (0, 0)
    assert path.read_bytes() == once


def test_identical_rows_within_the_old_name_are_not_treated_as_duplicates(tmp_path):
    path = make_db(tmp_path / "db", [row("LMSAL"), row("LMSAL")])
    assert migrate_source_names(path) == (2, 0)
    assert contents(path) == [row("SSW"), row("SSW")]


# --- databases holding both names -------------------------------------------

def test_mixed_database_does_not_double_a_record(tmp_path):
    other = row("LMSAL", begin="2024-05-14T12:40:00", cls="X1.2")
    path = make_db(tmp_path / "db", [row("SSW"), row("LMSAL"), other])
    assert migrate_source_names(path) == (1, 1)
    assert contents(path) == [row("SSW"), renamed([other])[0]]


@pytest.mark.parametrize("old_position, new_position", [("N10E10", None), (None, "N10E10")])
def test_mixed_database_keeps_the_position_whichever_row_had_it(tmp_path, old_position, new_position):
    path = make_db(tmp_path / "db", [row("LMSAL", position=old_position), row("SSW", position=new_position)])
    assert migrate_source_names(path) == (0, 1)
    assert contents(path) == [row("SSW", position="N10E10")]


@pytest.mark.parametrize("difference", [
    {"position": "S18W45"}, {"cls": "X1.6"}, {"end": "2024-05-14T02:20:00"}, {"region": 3697},
    {"region": None}, {"begin": "2024-05-14T02:04:00"}])
def test_mixed_database_keeps_rows_that_differ(tmp_path, difference):
    path = make_db(tmp_path / "db", [row("SSW"), row("LMSAL", **difference)])
    assert migrate_source_names(path) == (1, 0)
    assert contents(path) == [row("SSW"), row("SSW", **difference)]


def test_one_new_row_absorbs_only_one_old_row(tmp_path):
    path = make_db(tmp_path / "db", [row("SSW"), row("LMSAL"), row("LMSAL")])
    assert migrate_source_names(path) == (1, 1)
    assert contents(path) == [row("SSW"), row("SSW")]


def test_exact_twin_is_paired_before_a_row_without_a_position(tmp_path):
    path = make_db(tmp_path / "db", [row("LMSAL", position=None), row("LMSAL"), row("SSW")])
    assert migrate_source_names(path) == (1, 1)
    assert sorted(r[-1] or "" for r in contents(path)) == ["", "N10E10"]


def test_mixed_database_leaves_other_sources_alone(tmp_path):
    others = [row("NOAA"), row("NOAA"), row("NCEI")]
    path = make_db(tmp_path / "db", others + [row("SSW"), row("LMSAL")])
    migrate_source_names(path)
    assert contents(path) == others + [row("SSW")]


# --- safety -------------------------------------------------------------------

def test_a_failure_part_way_leaves_the_database_exactly_as_it_was(tmp_path):
    # the twin is deleted first and the rename then fails: the deletion has to be undone too
    path = make_db(tmp_path / "db", [row("SSW", position=None), row("LMSAL"), row("LMSAL", cls="C1.0")])
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TRIGGER fail BEFORE UPDATE OF source ON flares BEGIN SELECT RAISE(ABORT, 'boom'); END")
    conn.commit()
    conn.close()
    before = contents(path)
    with pytest.raises(sqlite3.IntegrityError, match="boom"):
        migrate_source_names(path)
    assert contents(path) == before


@pytest.fixture
def read_only(tmp_path):
    path = make_db(tmp_path / "db", OLD_ROWS, with_position=False)
    os.chmod(path, 0o444)
    yield path
    os.chmod(path, 0o644)


def test_a_read_only_old_database_can_still_be_queried_as_ssw(read_only, use):
    use(read_only)
    before = read_only.read_bytes()
    assert Counter(r["source"] for r in fs.getData()) == {"SSW": 3, "NOAA": 1, "NCEI": 1}
    assert len(fs.getData(source="SSW")) == len(fs.getData(source="lmsal")) == 3
    assert read_only.read_bytes() == before


def test_updating_a_read_only_old_database_says_why_and_changes_nothing(read_only, use):
    use(read_only)
    before = read_only.read_bytes()
    with pytest.raises(fs.FlareDatabaseError, match="couldn't be converted"):
        fs.update_database("SSW")
    assert read_only.read_bytes() == before


def test_updating_an_old_database_continues_from_its_old_rows(tmp_path, use, monkeypatch):
    path = use(make_db(tmp_path / "db", [row("LMSAL")]))
    monkeypatch.setattr(update, "_fetch_ssw", lambda cutoff: [{
        "event_id": "gev_20240514_0203", "event_start": "2024/05/14 02:03:00", "event_peak": "02:09:00",
        "event_stop": "02:19:00", "event_GOES": "X1.7", "event_position": "N10E10( 3664 )", "seen_in_dates": []}])
    assert fs.update_database("SSW") == {"SSW": {"added": 0}}   # the flare it already had is not added again
    assert contents(path) == [row("SSW")]

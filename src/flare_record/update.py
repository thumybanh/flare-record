"""
update.py — brings an existing flares.db up to date straight from the sources.

The installed package is a snapshot, so this lets a user catch up on their own. It only looks
at what the database already holds: each source is asked for flares newer than the newest one
it has, never for its whole history again.

    SSW  scrapes the archive snapshots dated from a week before its newest flare, merges the
           flares SSW listed more than one time (see dedupe.py), and adds them, replacing any
           version of the same flare the database already holds (SSW sometimes corrects an
           entry, hence the week of overlap).
    NOAA   downloads the daily event reports from two weeks before the newest flare's day to
           yesterday and replaces the rows of the days it got (a day whose report is not
           available keeps its rows). A report missing while a later one arrived is a gap: the
           update is partial and is reported as such.
    NCEI   downloads the current science-quality report (one file, republished whole) and
           replaces its rows, unless it looks incomplete.

A failure in one source leaves that source untouched and does not stop the others.

An update that could only fetch part of what it asked for (NOAA stopped partway, some SSW snapshots
missing) keeps the flares it did get, says so (a printed line and a UserWarning; the result keeps its usual
shape) and does not move that source's last_updated (see metadata.py): the next update retries the rest.
"""

import argparse
import ftplib
import io
import os
import re
import sqlite3
import tarfile
import tempfile
import warnings
from datetime import date, datetime, timedelta
from pathlib import Path

from ._lock import write_lock
from .db import canonical_source, get_db_path, install_bundled_database, migrate_source_names, validate_database
from .dedupe import merge_duplicates
from .exceptions import FlareDatabaseError
from . import metadata
from .setup import _ssw_rows, _load_ncei_flares, _load_noaa_flares

SOURCES = ("SSW", "NOAA", "NCEI")

SSW_BASE_URL = "https://www.lmsal.com/solarsoft"
SSW_INDEX_URL = "https://www.lmsal.com/solarsoft/latest_events_archive.html"
SSW_OVERLAP_DAYS = 7

NOAA_FTP_HOST = "ftp.swpc.noaa.gov"
NOAA_FTP_DIR = "pub/indices/events"    # one file per day, only the recent ones
NOAA_WAREHOUSE_DIR = "pub/warehouse"   # <year>/<year>_events.tar.gz for older days
# An update re-reads this many days before the newest NOAA flare. It is our choice, not NOAA's advice: it
# lets a report that was unavailable at the last update (and is followed by later ones) be picked up
# afterwards, and takes in corrections to reports already read. SWPC itself regenerates the previous three
# days daily (https://www.swpc.noaa.gov/products/solar-and-geophysical-event-reports). A gap older than
# this is not retried: rebuild the database or recover those days by hand.
NOAA_OVERLAP_DAYS = 14

NCEI_LISTING_URL = ("https://data.ngdc.noaa.gov/platforms/solar-space-observing-satellites/goes/multi/"
                    "l2/data/xrsf-l2-flrpt_science/csv/")
NCEI_NAME_RE = re.compile(r"sci_xrsf-l2-flrpt_geo_s\d{8}_e(\d{8})_v[\d-]+\.csv")
NCEI_MAX_LOSS = 0.01   # a new report may not lose more than 1% of its region numbers


def _newest(conn, source):
    value = conn.execute("SELECT MAX(begin_time) FROM flares WHERE source = ?", (source,)).fetchone()[0]
    return datetime.fromisoformat(value) if value else None


def _row_tuple(r):
    return (r["source"], r["begin_time"], r["peak_time"], r["end_time"],
            r["goes_class"], r["goes_class"][0], r["goes_magnitude"], r["active_region"], r.get("position"))


def _insert(conn, rows):
    conn.executemany(
        "INSERT INTO flares (source, begin_time, peak_time, end_time, "
        "goes_class, goes_family, goes_magnitude, active_region, position) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [_row_tuple(r) for r in rows])


class _Fetched(list):
    """What _fetch_ssw returns: the events, and how many snapshots it could not download."""
    failed = 0


def _need_rows(source, newest):
    if newest is None:
        raise FlareDatabaseError(
            f"The database has no {source} flares to continue from. "
            f"Rebuild it with flare-record-build, then update.")


# ---- SSW -------------------------------------------------------------------------------

def _parse_ssw_snapshot(html):
    """The events of one archive snapshot, shaped like events.json entries; None if the page has no event table."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")

    # the event table has gev_ names and a "Derived Position..." column (named differently over the
    # years); note tables may quote a row, so take the matching table with the most gev_ rows
    table, most = None, 0
    for candidate in soup.find_all("table"):
        cells = [c.get_text(" ", strip=True) for c in candidate.find_all(["th", "td"])]
        count = sum(c.startswith("gev_") for c in cells)
        if count > most and any(c.startswith("Derived Position") for c in cells):
            table, most = candidate, count
    if table is None:
        return None

    texts = [c.get_text(strip=True) for c in table.find_all("td")]
    events, i = [], 0
    while i < len(texts):
        if texts[i].startswith("gev_") and i + 5 < len(texts):
            events.append({"event_id": texts[i], "event_start": texts[i + 1], "event_stop": texts[i + 2],
                           "event_peak": texts[i + 3], "event_GOES": texts[i + 4],
                           "event_position": texts[i + 5]})
            i += 6
        else:
            i += 1
    return events


def _fetch_ssw(cutoff):
    """Every event in the archive snapshots dated on or after cutoff (YYYYMMDD)."""
    import httpx
    from bs4 import BeautifulSoup

    index = httpx.get(SSW_INDEX_URL, timeout=30, follow_redirects=True)
    index.raise_for_status()
    urls = []
    for a in BeautifulSoup(index.text, "html.parser").find_all("a"):
        href = a.get("href")
        if href and "last_events_" in href and href.split("last_events_")[1][:8] >= cutoff:
            urls.append(SSW_BASE_URL + "/" + href)

    print(f"  {len(urls)} SSW snapshots since {cutoff}")
    events, failed = {}, 0
    for n, url in enumerate(urls, 1):
        if n % 50 == 0:
            print(f"  {n}/{len(urls)} snapshots")
        try:
            response = httpx.get(url, timeout=30, follow_redirects=True)
            response.raise_for_status()
        except Exception:
            failed += 1
            continue
        for event in _parse_ssw_snapshot(response.text) or []:
            # the snapshots that list an entry are how the merge tells SSW's latest version from an older one
            events.setdefault(event["event_id"], dict(event, seen_in_dates=[]))["seen_in_dates"].append(url)
    if urls and failed == len(urls):
        raise FlareDatabaseError("none of the SSW snapshots could be downloaded")
    if failed:
        print(f"  {failed} snapshots could not be downloaded; they are retried on the next update")
    fetched = _Fetched(events.values())
    fetched.failed = failed
    return fetched


def _begin(text):
    try:
        return datetime.strptime(text, "%Y/%m/%d %H:%M:%S").isoformat()
    except (TypeError, ValueError):
        return None


def _update_ssw(conn, since=None, notes=None):
    newest = _newest(conn, "SSW")
    _need_rows("SSW", newest)
    cutoff = since or newest - timedelta(days=SSW_OVERLAP_DAYS)

    fetched = _fetch_ssw(cutoff.strftime("%Y%m%d"))
    if getattr(fetched, "failed", 0) and notes is not None:
        notes.append(f"{fetched.failed} SSW snapshots could not be downloaded")

    # each flare once, with every start time SSW gave it
    flares = []
    for event in merge_duplicates(fetched):
        for row in _ssw_rows([event]):
            starts = {row["begin_time"]} | {_begin(m["event_start"]) for m in event.get("merged_from") or []}
            flares.append((row, starts - {None}))
    if not flares:
        return 0

    # what the database already holds for those flares
    low = (datetime.fromisoformat(min(min(starts) for _, starts in flares)) - timedelta(days=1)).isoformat()
    by_key, by_begin = {}, {}
    for held in conn.execute(
            "SELECT rowid, begin_time, peak_time, end_time, goes_class, goes_magnitude, active_region, position "
            "FROM flares WHERE source = 'SSW' AND begin_time >= ?", (low,)):
        _, begin, peak, _, goes_class, _, _, position = held
        by_key.setdefault((goes_class, peak, position), []).append(held)
        by_begin.setdefault(begin, []).append(held)

    delete, insert = set(), []
    for row, starts in flares:
        # the same flare: same class, peak and position; or one of the start times SSW gave it with
        # the same position (an entry SSW revised in place, say a corrected class or region). Rows
        # stored before positions were kept have none, so they need the same peak time instead.
        held = list(by_key.get((row["goes_class"], row["peak_time"], row["position"]), [])) if row["peak_time"] else []
        for begin in starts:
            held += [h for h in by_begin.get(begin, [])
                     if h[7] == row["position"]
                     or (h[7] is None and (h[2] is None or row["peak_time"] is None or h[2] == row["peak_time"]))]
        held = list({h[0]: h for h in held}.values())

        fields = ("begin_time", "peak_time", "end_time", "goes_class", "goes_magnitude", "active_region", "position")
        if row["active_region"] is None:
            row = dict(row, active_region=next((h[6] for h in held if h[6] is not None), None))
        if len(held) == 1 and tuple(held[0][1:]) == tuple(row[f] for f in fields):
            continue   # already stored exactly like this
        delete |= {h[0] for h in held}
        insert.append(row)

    conn.executemany("DELETE FROM flares WHERE rowid = ?", [(i,) for i in delete])
    _insert(conn, insert)
    return len(insert) - len(delete)


# ---- NOAA --------------------------------------------------------------------------------

def _fetch_noaa_year(ftp, year, wanted, directory):
    archive = io.BytesIO()
    ftp.retrbinary(f"RETR /{NOAA_WAREHOUSE_DIR}/{year}/{year}_events.tar.gz", archive.write)
    archive.seek(0)
    got = set()
    with tarfile.open(fileobj=archive, mode="r:gz") as tar:
        for member in tar.getmembers():
            day = os.path.basename(member.name).replace("events.txt", "")
            if member.isfile() and day in wanted:
                with open(os.path.join(directory, f"{day}events.txt"), "wb") as f:
                    f.write(tar.extractfile(member).read())
                got.add(day)
    return got


def _fetch_noaa(first, last, directory):
    """Downloads NOAA's daily reports for first..last into directory.
    Returns (days written as YYYYMMDD, a message if it had to stop early else None)."""
    days = [(first + timedelta(n)).strftime("%Y%m%d") for n in range((last - first).days + 1)]
    fetched, problem = set(), None

    ftp = ftplib.FTP(NOAA_FTP_HOST, timeout=60)
    ftp.login()
    try:
        daily = {os.path.basename(p) for p in ftp.nlst(NOAA_FTP_DIR)}
        by_year = {}
        for day in days:
            if f"{day}events.txt" not in daily:
                by_year.setdefault(day[:4], set()).add(day)

        for year, wanted in sorted(by_year.items()):
            try:
                fetched |= _fetch_noaa_year(ftp, year, wanted, directory)
            except ftplib.error_perm:
                continue   # no archive for this year yet
            except Exception as e:
                problem = problem or f"stopped at the {year} archive ({e})"
                break

        ftp.cwd("/" + NOAA_FTP_DIR)
        for day in days:
            name = f"{day}events.txt"
            if name not in daily:
                continue
            part = os.path.join(directory, name + ".part")
            try:
                with open(part, "wb") as f:
                    ftp.retrbinary(f"RETR {name}", f.write)
            except Exception as e:
                if os.path.exists(part):
                    os.remove(part)
                problem = problem or f"stopped at {day} ({e})"
                break
            os.replace(part, os.path.join(directory, name))
            fetched.add(day)
    finally:
        try:
            ftp.quit()
        except Exception:
            pass
    return fetched, problem


def _update_noaa(conn, notes=None):
    newest = _newest(conn, "NOAA")
    _need_rows("NOAA", newest)
    first, last = newest.date() - timedelta(days=NOAA_OVERLAP_DAYS), date.today() - timedelta(days=1)
    if first > last:
        return 0

    with tempfile.TemporaryDirectory() as directory:
        fetched, problem = _fetch_noaa(first, last, directory)
        rows = _load_noaa_flares(directory)
    if problem:
        print(f"  NOAA {problem}; the days after it are retried on the next update")
        if notes is not None:
            notes.append(f"NOAA {problem}")

    # A report that did not arrive is not the same as one with no flares in it: the first leaves the day's
    # rows alone, the second (a file with no XRA lines) replaces them with nothing. A missing report with a
    # later one retrieved is a gap; missing days after the last retrieved one are just not published yet.
    if fetched and notes is not None:
        newest_got = max(fetched)
        gaps = [d for d in (first + timedelta(n) for n in range((last - first).days + 1))
                if d.strftime("%Y%m%d") not in fetched and d.strftime("%Y%m%d") < newest_got]
        if gaps:
            shown = ", ".join(d.isoformat() for d in gaps[:10]) + (f" and {len(gaps) - 10} more" if len(gaps) > 10 else "")
            notes.append(f"no NOAA report for {shown} although later days were retrieved")

    # a day's report is complete, so it replaces whatever the database had for that day
    removed = 0
    for day in sorted(fetched):
        removed += conn.execute("DELETE FROM flares WHERE source = 'NOAA' AND substr(begin_time, 1, 10) = ?",
                                (f"{day[:4]}-{day[4:6]}-{day[6:]}",)).rowcount
    rows = list({_row_tuple(r): r for r in rows}.values())
    _insert(conn, rows)
    return len(rows) - removed


# ---- NCEI --------------------------------------------------------------------------------

def _fetch_ncei(directory):
    import httpx
    listing = httpx.get(NCEI_LISTING_URL, timeout=60, follow_redirects=True)
    listing.raise_for_status()
    names = set(m.group(0) for m in NCEI_NAME_RE.finditer(listing.text))
    if not names:
        raise FlareDatabaseError("no SciQuality report found in the NCEI listing")
    name = max(names, key=lambda n: NCEI_NAME_RE.fullmatch(n).group(1))
    path = os.path.join(directory, name)
    print(f"  downloading {name}")
    with httpx.stream("GET", NCEI_LISTING_URL + name, timeout=300, follow_redirects=True) as response:
        response.raise_for_status()
        with open(path, "wb") as f:
            for chunk in response.iter_bytes():
                f.write(chunk)
    return path


def _update_ncei(conn, notes=None):   # all or nothing: it either replaces the rows or raises
    with tempfile.TemporaryDirectory() as directory:
        rows = _load_ncei_flares(_fetch_ncei(directory))

    have, have_regions = conn.execute(
        "SELECT COUNT(*), COUNT(active_region) FROM flares WHERE source = 'NCEI'").fetchone()
    regions = sum(1 for r in rows if r["active_region"] is not None)
    # NCEI has published reports that kept every row but blanked columns: don't swap those in
    if len(rows) < have or regions < have_regions * (1 - NCEI_MAX_LOSS):
        raise FlareDatabaseError(
            f"the new NCEI report has {len(rows)} flares ({regions} with a region) against the "
            f"{have} ({have_regions}) already stored, so it looks incomplete; keeping what you have")

    conn.execute("DELETE FROM flares WHERE source = 'NCEI'")
    _insert(conn, rows)
    return len(rows) - have


# ---- entry points ------------------------------------------------------------------------

def _parse_since(since):
    if since is None:
        return None
    if isinstance(since, datetime):
        return since
    if isinstance(since, date):
        return datetime(since.year, since.month, since.day)
    try:
        return datetime.strptime(str(since).strip().replace("-", ""), "%Y%m%d")
    except ValueError:
        raise ValueError(f"since must be a date like 20240514 or 2024-05-14, got {since!r}") from None


def _check_sources(sources):
    if sources is None:
        return list(SOURCES)
    names = [sources] if isinstance(sources, str) else list(sources) if isinstance(sources, (list, tuple, set)) else []
    cleaned = [canonical_source(s) if isinstance(s, str) else s for s in names]
    if not cleaned or any(s not in SOURCES for s in cleaned):
        raise ValueError(f"sources must be some of {list(SOURCES)}, got {sources!r}")
    return list(dict.fromkeys(cleaned))


def update_database(sources=None, output_path=None, since=None):
    """Adds the flares published since the database was last updated.

    sources: "SSW", "NOAA", "NCEI" or a list of them; omit for all three. "LMSAL", the name
             SSW had in earlier builds, is still accepted; the result is keyed "SSW".
    output_path: the database to update (defaults to the one getData() reads).
    since: SSW only: re-read its archive from this date ("20240514", "2024-05-14" or a date)
           instead of from a week before the newest flare. Merges the duplicates SSW listed
           from then on, including in databases built before positions were stored.

    Returns {source: {"added": n}} or {source: {"error": message}}; "added" is the net change
    in that source's rows. A source that fails is left as it was and the others still run.
    A source that delivered only part of what it asked for (an interrupted NOAA download, SSW
    snapshots that could not be fetched) keeps what it got, prints a PARTIAL line and raises a
    UserWarning; the result keeps its usual {"added": n} shape, and its last_updated in
    get_database_info() does not advance.
    Continues from the database you have: the one that ships with the package is copied to the
    default location first if you have none (flare-record-build makes a fresh one).
    While it runs, build_database() and download_database() on the same file wait for it to finish;
    if another of them is already writing to it, this waits up to 30 seconds and then raises
    FlareDatabaseError without changing anything (see build_database()).
    """
    names = _check_sources(sources)
    since = _parse_since(since)
    if since is not None and "SSW" not in names:
        raise ValueError("since only applies to SSW")
    path = Path(output_path) if output_path else get_db_path()
    install_bundled_database(path)   # first, outside the lock below: without hard links, it takes the lock itself
    # One writer at a time (see build_database()): a build or download must not move a new file into
    # place while this has the old one open, or the rows added here would be lost with it.
    with write_lock(path, FlareDatabaseError, f"Nothing was changed in {path}.", create_folder=False):
        return _update_locked(path, names, since)


def _update_locked(path, names, since):
    """The part of update_database() that runs under the write lock."""
    validate_database(path)
    try:
        migrate_source_names(path)   # a database from an earlier build must say SSW before there is anything to continue from
    except sqlite3.OperationalError as e:
        raise FlareDatabaseError(
            f"The database at {path} still uses the old name LMSAL and couldn't be converted ({e}). "
            f"Check that the file is writable and not open elsewhere; nothing was changed.") from e

    updaters = {"SSW": lambda conn, notes: _update_ssw(conn, since, notes), "NOAA": _update_noaa, "NCEI": _update_ncei}
    results = {}
    conn = sqlite3.connect(str(path))
    try:
        with conn:
            if "position" not in {row[1] for row in conn.execute("PRAGMA table_info(flares)")}:
                conn.execute("ALTER TABLE flares ADD COLUMN position TEXT")   # databases built by an older version
            metadata.ensure_table(conn)   # likewise, from before metadata was kept
        for name in names:
            print(f"Updating {name}...")
            try:
                with conn:   # all of this source's changes, or none of them
                    partial = []   # what the source couldn't deliver, if it got only part of it
                    added = updaters[name](conn, partial)
                    if partial:
                        # the flares it did get stay, but the source isn't "fully refreshed": last_updated keeps its old value
                        message = (f"{name} update was partial ({'; '.join(partial)}); the flares received were kept, "
                                   f"last_updated for {name} was not advanced, the rest is retried on the next update")
                        print(f"  PARTIAL: {message}")
                        warnings.warn(message, UserWarning, stacklevel=2)
                        results[name] = {"added": added}
                    else:
                        metadata.record_update(conn, name)   # commits with this source's rows
                        results[name] = {"added": added}
            except Exception as e:
                results[name] = {"error": str(e) or type(e).__name__}
    finally:
        conn.close()
    return results


def _update_cli(argv=None):
    # Entry point for the `flare-record-update` command.
    parser = argparse.ArgumentParser(
        prog="flare-record-update",
        description="Bring your flare database up to date from SSW, NOAA and NCEI.")
    parser.add_argument("--source", nargs="+", metavar="SOURCE", type=canonical_source, choices=SOURCES,
                        help="which sources to update (default: all): ssw noaa ncei (lmsal still means ssw)")
    parser.add_argument("--since", metavar="YYYYMMDD",
                        help="re-read SSW's archive from this date, to merge its duplicates from then on")
    args = parser.parse_args(argv)

    try:
        results = update_database(args.source, since=args.since)
    except (FlareDatabaseError, ValueError) as e:
        raise SystemExit(str(e))

    print()
    for name, result in results.items():
        print(f"{name}: " + (f"{result['added']:+d} flares" if "error" not in result else f"FAILED, {result['error']}"))
    if any("error" in r for r in results.values()):
        raise SystemExit(1)

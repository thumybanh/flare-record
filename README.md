# Flare Record

Flare Record (`flare_record`) is a Python package for searching solar flare records from three
catalogs in one local SQLite database:

- **SSW**: the SolarSoft Latest Events archive, hosted by the Lockheed Martin Solar and
  Astrophysics Laboratory (LMSAL).
- **NOAA**: the NOAA Space Weather Prediction Center (SWPC) daily solar event reports.
- **NCEI**: the NOAA National Centers for Environmental Information (NCEI) science-quality GOES
  X-ray flare report.

![How flare_record works: source data is cleaned into one SQLite file, flares.db (shipped with the package, updated on demand), and getData turns your filters into one SQL query on it](docs/how-it-works.svg)

```python
import flare_record as fs

fs.getData(GOESclass='X1', timerange='20240514', source='NOAA')
```

```
[{'source': 'NOAA', 'begin_time': '2024-05-14T02:03:00', 'peak_time': '2024-05-14T02:09:00',
  'end_time': '2024-05-14T02:19:00', 'goes_class': 'X1.7', 'active_region': 3664},
 {'source': 'NOAA', 'begin_time': '2024-05-14T12:40:00', 'peak_time': '2024-05-14T12:55:00',
  'end_time': '2024-05-14T13:05:00', 'goes_class': 'X1.2', 'active_region': 3664}]
```

The package ships with a database snapshot (built 2026-11-17, 189,556 records), so queries need
no network access. Updating the database from the three sources is optional and runs only when
you ask for it.

## Contents

- [Installation](#installation)
- [Quick start](#quick-start)
- [What getData returns](#what-getdata-returns)
- [Querying](#querying)
- [Recipes](#recipes)
- [Updating the data](#updating-the-data)
- [Identifying your data](#identifying-your-data)
- [Data quality and limitations](#data-quality-and-limitations)
- [Building and downloading databases](#building-and-downloading-databases)
- [API reference](#api-reference)
- [Configuration](#configuration)
- [Errors](#errors)
- [How it works](#how-it-works)
- [Tests](#tests)
- [Citation](#citation)
- [Contributing](#contributing)
- [License](#license)

## Installation

Flare Record requires Python 3.9 or newer. Its two dependencies, `httpx` and `beautifulsoup4`,
are installed automatically and are used only for downloading and updating data.

For research, install an exact release, so that the code and the bundled snapshot are the same
every time:

```bash
pip install git+https://github.com/thumybanh/flare-record.git@v1.0.0
```

Check the installed version with `python -c "import flare_record; print(flare_record.__version__)"`.

For development, clone the repository and install it in editable mode with the test
dependencies (see [CONTRIBUTING.md](CONTRIBUTING.md)):

```bash
git clone https://github.com/thumybanh/flare-record
pip install -e "flare-record[test]"
```

The source code is in `src/flare_record/`; the package is imported as `flare_record`.

## Quick start

```python
import flare_record as fs

results = fs.getData(source='NOAA', flareType='x')
print(len(results))              # 281
print(results[0]['goes_class'])  # X2.1
```

The first query copies the bundled snapshot to `~/.flare_record/flares.db` (about 30 MB). Your
copy changes only when you update or replace it. To add the flares published since the
snapshot, run:

```bash
flare-record-update
```

See [Updating the data](#updating-the-data). `help(fs.getData)` lists every query option.

## What getData returns

`getData()` returns a list of dicts sorted by `begin_time`. Each dict has exactly six fields:

```python
{
    'source': 'SSW',                      # 'SSW', 'NOAA' or 'NCEI'
    'begin_time': '2015-08-05T21:26:00',  # UTC
    'peak_time': '2015-08-05T21:29:00',   # UTC, or None
    'end_time': '2015-08-05T21:29:00',    # UTC, or None
    'goes_class': 'B7.1',                 # GOES class as reported by the source, written 'X1.0' style
    'active_region': 2396,                # 4-digit NOAA active region number, or None
}
```

- Times are ISO 8601 strings in UTC, so they sort and compare correctly as text. Use
  `datetime.fromisoformat(r['begin_time'])` to get a `datetime`.
- A flare usually appears once per catalog that lists it. The catalogs can differ on class and
  times (on 2024-05-10 at 06:27, NOAA gives X3.9 and SSW X4.0), and each row is kept as its
  source reported it. Rows from different catalogs are not linked to each other.
- `getData()` does not return flare locations, catalog event identifiers or the cross-catalog
  matching flags of the solar-events-dashboard. The database stores SSW's position text for
  internal duplicate merging, but it is not part of the query output.

## Querying

`getData(source=None, timerange=None, flareType=None, GOESclass=None, activeRegion=None)`

| Parameter | Filters on | Examples |
|---|---|---|
| `source` | Catalog | `'SSW'`, `'NOAA'`, `'NCEI'`, or a list, tuple or set such as `['SSW', 'NOAA']` |
| `timerange` | When the flare began | `'2024'`, `'202405'`, `'20240514'`, `'2024-05-14'`, `('20240501', '20240531')` |
| `flareType` | Class family | `'a'`, `'b'`, `'c'`, `'m'`, `'x'` (or uppercase) |
| `GOESclass` | Family, class bin or exact class | `'X'`, `'X1'`, `'X1.0'`, `'C1.23'` |
| `activeRegion` | NOAA active region | `13664`, `'3664'`, `'AR13664'` |

- Every filter is optional; with none, every row is returned. Filters combine with AND.
- Text is case-insensitive and surrounding spaces are ignored.
- Filters that cannot both be true, such as `flareType='m'` with `GOESclass='X1'`, return `[]`.
- Values that make no sense raise `ValueError` (see [Errors](#errors)).
- `'LMSAL'`, the name SSW had in earlier databases of this package, is still accepted as a
  `source` and returns SSW rows, which are labelled `'SSW'`.

The examples below use the bundled snapshot.

```python
fs.getData(source='NOAA', flareType='x')                   # 281 flares: every NOAA X-class flare
fs.getData(timerange='20240514')                           # 24 flares: 11 SSW, 6 NOAA, 7 NCEI
fs.getData(source='SSW', timerange='20240514')             # 11 flares
fs.getData(source=['SSW', 'NOAA'], timerange='20240514')   # 17 flares
fs.getData()                                               # 189,556 flares
```

**`timerange`.** A flare matches if it *began* inside the range.

| You pass | It means |
|---|---|
| `'2024'` | All of 2024 |
| `'202405'`, `'2024-05'` or `'2024/05'` | All of May 2024 |
| `'20240514'`, `'2024-05-14'` or `'2024/05/14'` | All of that day |
| `datetime.date(2024, 5, 14)` | All of that day |
| `datetime.datetime(2024, 5, 14, 12, 0)` | That minute |
| `(start, end)` using any of the above | From the start of `start` to the end of `end` |

```python
from datetime import datetime

fs.getData(flareType='x', timerange='2024')         # 157 flares
fs.getData(flareType='x', timerange='2024-05')      # 62 flares
fs.getData(timerange=(datetime(2024, 5, 14, 12), datetime(2024, 5, 14, 18)))   # 12 flares
```

Timezone-aware datetimes are converted to UTC; naive ones are treated as UTC. Impossible dates
(`'20240231'`), a start after the end, and values that are not dates raise `ValueError`.

**`GOESclass`.** Classes are matched at the precision you type.

| You pass | It matches |
|---|---|
| `'X'` | The whole X family (same as `flareType='x'`) |
| `'X1'` | The X1 bin: X1.0 to X1.9 |
| `'X1.0'` | Exactly X1.0, including older NOAA records written `X1` |
| `'C1.2'` | C1.2, and two-decimal NOAA classes that round to it (`C1.17`, `C1.21`) |
| `'C1.23'` | Exactly C1.23 |

```python
fs.getData(GOESclass='X1', timerange='202405')                          # 39 flares
fs.getData(GOESclass='X1.0', source='NOAA', timerange=('1996', '2002'))  # 8 flares
```

**`activeRegion`.** NOAA reuses 4-digit region numbers since 2002, so region 13664 is often
written 3664. Regions are stored as 4-digit numbers, and `13664`, `3664`, `'13664'`, `'AR3664'`
and `'ar 13664'` all find the same region. Flares without a recorded region never match.

```python
fs.getData(activeRegion=13664, flareType='x')                                    # 34 flares
fs.getData(GOESclass='X1', source='NOAA', timerange='20240514', activeRegion='AR3664')   # 2 flares
```

## Recipes

Results are plain lists of dicts, so ordinary Python is enough.

```python
from collections import Counter

# Count by class family
Counter(r['goes_class'][0] for r in fs.getData(timerange='202405', source='NOAA'))
# Counter({'C': 235, 'M': 122, 'X': 21})

# Count by catalog
Counter(r['source'] for r in fs.getData(flareType='x', timerange='2024'))
# Counter({'NOAA': 54, 'NCEI': 52, 'SSW': 51})

# Strongest flare in a region (rank the letter first: A < B < C < M < X)
def strength(r):
    return 'ABCMX'.index(r['goes_class'][0]), float(r['goes_class'][1:] or 0)

max(fs.getData(activeRegion=3664), key=strength)['goes_class']   # 'X8.7'
```

**Compare the catalogs.** Grouping rows by begin time shows where the catalogs agree. This pairs
rows only when their begin times are identical; catalogs often differ by a minute or more, so a
flare listed under one key may appear under a nearby time in another catalog.

```python
from collections import defaultdict

by_start = defaultdict(dict)
for r in fs.getData(flareType='x', timerange='202405'):
    by_start[r['begin_time']][r['source']] = r['goes_class']

by_start['2024-05-03T02:11:00']   # {'SSW': 'X1.7', 'NOAA': 'X1.6', 'NCEI': 'X1.6'}
```

**Duration.** Read [Timestamps and durations](#timestamps-and-durations) before analyzing
durations.

```python
from datetime import datetime

def duration_minutes(r):
    if r['end_time'] is None:
        return None
    return (datetime.fromisoformat(r['end_time']) - datetime.fromisoformat(r['begin_time'])).total_seconds() / 60

duration_minutes(fs.getData(source='NOAA', GOESclass='X8.7', timerange='2024')[0])   # 16.0
```

**Save to CSV, or use pandas** (pandas is not required by the package):

```python
import csv

results = fs.getData(flareType='x', timerange='2024')
with open('x_flares_2024.csv', 'w', newline='') as f:
    writer = csv.DictWriter(f, fieldnames=results[0].keys())
    writer.writeheader()
    writer.writerows(results)

# import pandas as pd; df = pd.DataFrame(results)
```

## Updating the data

`flare-record-update` (or `update_database()` in Python) adds the flares each catalog has
published since the newest one in your database. It continues from your database rather than
rebuilding it, and a second run right after the first adds nothing.

```bash
flare-record-update                    # all three catalogs
flare-record-update --source noaa      # one catalog
flare-record-update --source ssw noaa  # several
```

```python
fs.update_database()                   # all three
fs.update_database(['SSW', 'NCEI'])
# {'SSW': {'added': 113}, 'NCEI': {'added': 81957}}
```

Each catalog is updated in its own way:

| Catalog | Update strategy |
|---|---|
| SSW | Reads the archive snapshots from one week before your newest SSW flare. Entries SSW listed more than once are merged, and each flare replaces any older version of itself. The week of overlap picks up entries SSW corrected after posting. |
| NOAA | Reads the daily event reports from 14 days before your newest NOAA flare to yesterday. The rows of each day whose report was retrieved are replaced; a day whose report is unavailable keeps its rows. |
| NCEI | Downloads NCEI's current report, which always covers the whole record, and replaces all NCEI rows. A report with fewer flares, or one that loses more than 1% of its region numbers, is refused. |

**Failures and partial updates.** Each catalog is updated in its own transaction. A catalog that
cannot be reached is left exactly as it was and reported as `{'NCEI': {'error': '...'}}` (the
command exits with status 1), while the others still update. A catalog that delivers only part
of what was requested (an interrupted NOAA download, a missing NOAA day with a later day
retrieved, or SSW snapshots that could not be fetched) keeps the flares it received, prints a
`PARTIAL:` line and raises a `UserWarning`; its `last_updated` value does not advance, and the
next update retries the rest. The result keeps its usual `{'added': n}` form.

**NOAA's 14-day overlap.** NOAA regenerates the reports of the previous three days every day to
include late additions and corrections
([SWPC event reports](https://www.swpc.noaa.gov/products/solar-and-geophysical-event-reports)).
Re-reading 14 days (a choice of this package, `NOAA_OVERLAP_DAYS`) picks up those corrections and
days that were unavailable at the previous update, without adding any flare twice. An empty
report replaces that day's rows with nothing; an unavailable report leaves them unchanged. Gaps
and corrections older than 14 days are not revisited; rebuild the database to include them.

**SSW duplicates.** SSW sometimes lists one flare twice, with start times a few minutes apart.
Two SSW entries are treated as one flare when they have the same GOES class, peak time and
position (ignoring the active region number). Databases built before positions were stored can
be cleaned by re-reading SSW's archive from a chosen date:

```bash
flare-record-update --source ssw --since 20240101
```

**First use and upgrades.** If you have no database, the bundled snapshot is copied first, so a
fresh installation can update immediately. Installing a newer version of the package never
replaces your database; delete `~/.flare_record/flares.db` to start from the newer snapshot.

## Identifying your data

Because the data change when you update them, an analysis should record which data it used.
`get_database_info()` describes the database that `getData()` reads. For the bundled snapshot:

```python
>>> fs.get_database_info()
{'package_version': '1.0.0',
 'snapshot_date': '2026-11-17',
 'dataset_id': 'e76d1fc51f5d25a1747f91de287573ee41f79e8310c9be4b0da1a4262fa59a95',
 'total_records': 189556,
 'sources': {
     'SSW':  {'records': 50579, 'last_updated': None,
              'earliest_event': '2002-09-26T11:40:00', 'latest_event': '2026-11-16T23:31:00'},
     'NOAA': {'records': 56804, 'last_updated': None,
              'earliest_event': '1996-07-31T01:32:00', 'latest_event': '2026-11-16T23:31:00'},
     'NCEI': {'records': 82173, 'last_updated': None,
              'earliest_event': '1995-01-03T00:04:00', 'latest_event': '2026-11-15T21:16:00'}}}
```

| Field | Meaning |
|---|---|
| `package_version` | The installed version of the code. |
| `snapshot_date` | When the database was first built (ISO 8601, UTC). Updates do not change it. |
| `dataset_id` | SHA-256 fingerprint of the flare records (see below). |
| `total_records` | Number of flare records in the database. |
| `records` | Records stored for that catalog. |
| `last_updated` | When that catalog last had a fully successful build or update (ISO 8601, UTC). Failed and partial updates leave it unchanged. `None` when not recorded, as in the bundled snapshot. |
| `earliest_event`, `latest_event` | Begin time of the catalog's first and last record. |

`dataset_id` is a SHA-256 hash over every flare record (source, times, class, magnitude, active
region and SSW position), sorted, so row order does not matter. Any change to a record changes
it; an update that changes no record leaves it unchanged. It identifies the data but cannot
restore them.

**For reproducible research:**

- Report `package_version`, `snapshot_date` and `dataset_id`.
- Install an exact release (`@v1.0.0`).
- Keep a copy of the database you analyzed (`cp ~/.flare_record/flares.db my-study.db`) and point
  `FLARE_RECORD_DB` at it, which also keeps updates from changing it.

## Data quality and limitations

Flare Record stores each catalog's records as the catalog published them. It does not rescale,
correct, filter or flag records. The counts in this section are for the bundled snapshot (built
2026-11-17); an updated or rebuilt database will differ.

### Historical GOES calibration differences

GOES flare classes are based on the peak 1–8 Å (XRS-B, 0.1–0.8 nm) X-ray irradiance. Until
GOES-16 became NOAA's primary operational X-ray satellite on 9 December 2019, the operational
GOES-8 to GOES-15 irradiances distributed by SWPC included scaling factors (0.7 for XRS-B, 0.85
for XRS-A) that had been applied to match the earlier GOES-7 measurements. NCEI's
science-quality reprocessed data remove these factors and report irradiances in physical units,
as do the GOES-16 and later data. For flares before the transition, science-quality irradiances
are therefore about 1/0.7 ≈ 1.43 times the operational values; NOAA's example is an X2.5 flare
reported operationally from GOES-15 that corresponds to X3.6 in the science-quality data
([GOES-R XRS L2 User's Guide](https://data.ngdc.noaa.gov/platforms/solar-space-observing-satellites/goes/goes16/l2/docs/GOES-R_XRS_L2_Data_Users_Guide.pdf);
[science-quality GOES 8–15 XRS readme](https://www.ncei.noaa.gov/data/goes-space-environment-monitor/access/science/xrs/GOES_1-15_XRS_Science-Quality_Data_Readme.pdf)).

Hu et al. ([2025](https://doi.org/10.48550/arXiv.2512.13417)) found that historical SSW
classifications follow the operational scaling as well: before the GOES-16 transition, SSW
classes differ from the science-quality classes by about the same factor as SWPC's, and agree
with SWPC more closely than with any other catalog.

In Flare Record, NOAA and pre-2019 SSW classes are therefore on the operational scale and NCEI
classes on the science-quality scale. The same class filter can select different flares in
different catalogs. In March 2015, for example:

```python
from collections import Counter

march_x = fs.getData(timerange='2015-03', flareType='X')
dict(sorted(Counter(r['source'] for r in march_x).items()))   # {'NCEI': 3, 'NOAA': 1, 'SSW': 1}
```

| Peak time (UTC) | SSW | NOAA | NCEI |
|---|---|---|---|
| 2015-03-03 01:35 | M8.2 | M8.2 | X1.1 |
| 2015-03-07 22:22 | M9.2 | M9.2 | X1.3 |
| 2015-03-11 16:22 (NCEI: 16:21) | X2.1 | X2.1 | X3.1 |

The calibration convention is not the only reason catalogs disagree. They also differ in event
detection, start and end times, region assignment and duplicate entries, and the class ratios
of individual flares are not exactly 1/0.7 (X2.1 and X3.1 above). The catalogs are not
independent observations either: all three are derived from GOES XRS measurements, and SSW
closely follows SWPC. For historical or threshold-based studies, especially across December
2019, use one catalog consistently or convert classes explicitly, and state which you did.

### Timestamps and durations

**End and peak dates are inferred for SSW and NOAA.** NCEI gives a full date and time for the
start, peak and end. SSW gives a full date only for the start, and NOAA only the date of the
daily report; their peak and end times are clock times. Flare Record places each clock time on
the start's date and moves it to the next day when it is earlier than the start time, assuming
the flare crossed midnight. A time equal to the start time stays on the same day. Durations are
not capped, so an end time a few minutes before the start time becomes an end almost 24 hours
later. Ends fall on a later date than the start in 792 SSW and 719 NOAA records (and in 887 NCEI
records, from NCEI's own dates).

**Unusual timestamps** in the bundled snapshot:

| | SSW | NOAA | NCEI |
|---|---|---|---|
| More than 6 hours from `begin_time` to `end_time` | 45 | 34 | 0 |
| ... of which the end date was inferred as the next day | 16 | 15 | – |
| `peak_time` later than `end_time` | 19 | 11 | 0 |
| `begin_time` equal to `end_time` | 12 | 4 | 0 |

- **Long durations** reach 1,360 minutes in SSW and NOAA; NCEI's longest is 238 minutes. Some
  are plausible long-duration flares, such as the M1.7 of 2012-07-17 from 12:03 to 19:04 (one
  day, in both catalogs). Others look like a start or end time recorded wrongly upstream, such
  as the B4.5 of 2020-04-07, listed in both catalogs with start 01:46, peak 01:59 and end 00:26,
  which becomes a 22.7-hour flare. SSW and NOAA give identical start and end times for 13 of the
  long records, so their agreement is not independent confirmation.
- **Peak after end** comes from the sources: either the peak is later than the end on the same
  day, or the peak clock time is earlier than the start (and so moved to the next day) while the
  end time is not.
- **End equal to start**: 11 of the 12 SSW records have a later peak, so their end time is
  probably a placeholder.

These records match the source files they came from, and some long records are real flares, so
they are kept unchanged. For duration analyses, check that the peak lies between start and end,
decide how to treat ends inferred across midnight, and examine long durations individually
rather than applying a fixed cutoff:

```python
def ordered(r):
    """True if begin <= peak <= end, for the times that are given (ISO strings sort by time)."""
    times = [t for t in (r['begin_time'], r['peak_time'], r['end_time']) if t is not None]
    return times == sorted(times)

len([r for r in fs.getData(source='SSW') if not ordered(r)])   # 19
```

### Other source characteristics

| | SSW | NOAA | NCEI |
|---|---|---|---|
| Records | 50,579 | 56,804 | 82,173 |
| First flare | 2002-09-26 | 1996-07-31 | 1995-01-03 |
| Last flare | 2026-11-16 | 2026-11-16 | 2026-11-15 |
| Records with no active region | about 11,300 | about 15,500 | about 44,800 |

- **Class formats.** NOAA reports from 1997–2002 sometimes write `X1`, `C1.23` or `C6,2`, and
  SSW wrote some 2006–2009 A-class flares in lowercase (`a3.7`). They are stored as `X1.0`,
  `C1.23`, `C6.2` and `A3.7`.
- **Missing magnitudes.** On 1999-12-21 NOAA recorded three flares as just `C`; only
  `flareType='c'` or `GOESclass='C'` finds them.
- **Classes below 1**, such as `C0.9`, appear as the sources report them. `GOESclass='C'`
  includes `C0.9`; `GOESclass='C1'` does not.
- **Near-duplicate NOAA rows.** NOAA sometimes lists one flare twice with slightly different
  details (for example AR 13664, X1.0 at 2024-05-08 21:08). Only rows identical in every column
  are removed, so both are kept.

## Building and downloading databases

Most users only need the bundled snapshot and `flare-record-update`. A database can also be
built from source files or downloaded.

**Building.** `flare-record-build` and `build_database()` build a new database from SSW's
`events.json`, a folder of NOAA `YYYYMMDDevents.txt` reports and, optionally, an NCEI report
CSV. These files are kept in the
[`solar-events-dashboard`](https://github.com/thumybanh/solar-events-dashboard) repository;
run the command from its root, or set the paths (see [Configuration](#configuration)). A build
replaces the database at the output path, including any updates made to it.

**Downloading.** `download_database(url)` downloads a pre-built database file. The file must be
a complete SQLite database that passes SQLite's integrity check and has a `flares` table with
the required columns and at least one row; HTML or JSON pages, empty, truncated or corrupted
files are rejected. These checks show that the file is a usable flare database, not where it
came from or that its records are correct, so download only from sources you trust and compare
`dataset_id` with the publisher's value if one is given.

**Safe replacement.** A build or download never writes into an existing database. The new
database is written to a temporary file (`.<name>.<random>.tmp`) in the same folder, checked,
and then moved over the old file in one atomic `os.replace()` step. If any step fails, the
temporary file is removed and the existing database is left byte-for-byte unchanged; where there
was no database, nothing is created. A replaced file keeps its permissions, and if the output
path is a symbolic link, the file it points to is replaced. To keep the old database, write to a
different `output_path`. A process killed outright may leave a `.tmp` file behind, which is
never read as a database and can be deleted.

**Concurrent access.** Builds, downloads and updates of the same database take turns: each
holds an operating-system lock on an empty file beside the database (`flares.db.lock`; `flock`
on Linux and macOS, `msvcrt.locking` on Windows). This keeps an update's records from being lost
when another process replaces the file.

- An operation that finds another one writing to the same file waits up to 30 seconds, then
  raises its usual error without changing anything.
- The lock is released when the process ends, even if it crashes or is killed, so it never
  goes stale. The lock file itself remains; do not delete it while an operation is running.
- Queries never wait. An ordinary query takes no lock and writes nothing. Two writes a query can
  make are coordinated as well: converting a database from an earlier version that still labels
  SSW as `LMSAL` (skipped while another operation holds the lock, and retried by a later query),
  and the first-use copy of the bundled snapshot, which never overwrites an existing database.
- A build or download is also refused while a SQLite `-journal`, `-wal` or `-shm` file exists
  beside the database, which indicates that another program is writing to it or stopped while
  writing.
- The lock coordinates Flare Record's own operations, not other programs. On network file
  systems, whether it is enforced depends on the server. On a file system without file locking,
  operations that need the lock raise an error explaining this.

## API reference

The package exposes five functions:

| Function | Purpose |
|---|---|
| `getData(source=None, timerange=None, flareType=None, GOESclass=None, activeRegion=None)` | Query the database; see [Querying](#querying) and [What getData returns](#what-getdata-returns). |
| `update_database(sources=None, output_path=None, since=None)` | Add newly published flares from SSW, NOAA and/or NCEI; see [Updating the data](#updating-the-data). |
| `get_database_info()` | Describe the database `getData()` reads; see [Identifying your data](#identifying-your-data). |
| `build_database(events_json_path, noaa_data_dir, output_path=None, ncei_csv_path=None)` | Build a database from source files and return its path. |
| `download_database(url, output_path=None)` | Download a pre-built database and return its path. |

- **`getData`** raises `ValueError` for an unusable filter value and `FlareDatabaseError` if the
  database is missing or invalid.
- **`update_database`**: `sources` is `'SSW'`, `'NOAA'`, `'NCEI'` or a list of them (all three
  by default; `'LMSAL'` is accepted for SSW). `since` (for example `'2024-01-01'`) makes the SSW
  update re-read its archive from that date and requires SSW among the sources. It returns
  `{source: {'added': n}}`, where `n` is the net change in that catalog's rows, or
  `{source: {'error': message}}` for a catalog that failed. It raises `ValueError` for an
  unknown source and `FlareDatabaseError` if the database is missing or invalid or another
  operation keeps it locked.
- **`get_database_info`** changes nothing in the database, works on read-only files, and reads
  all values in one transaction, so they always describe the same state of the file.
- **`build_database`** writes to `output_path`, by default the database `getData()` reads.
  `ncei_csv_path` adds an NCEI report's flares as source `'NCEI'`. Lines in the input files that
  cannot be read as a flare are skipped. It raises `FlareDatabaseBuildError` if an input is
  missing or cannot be read, if no flare is read at all, or if the new database cannot be
  written, checked or moved into place.
- **`download_database`** writes to `output_path`, by default the database `getData()` reads,
  and raises `FlareDatabaseDownloadError` for HTTP errors, timeouts, network failures, invalid
  files or a failed replacement.

Command-line tools:

| Command | Purpose |
|---|---|
| `flare-record-update [--source SOURCE ...] [--since YYYYMMDD]` | Calls `update_database()`. Exits with status 1 if a catalog failed. |
| `flare-record-build` | Calls `build_database()` with paths from environment variables or `data/` in the current folder. Takes no arguments. Prints a one-line error and exits with status 1 if the build fails. |

`flare_record.__version__` gives the package version.

## Configuration

| Environment variable | Used by | Default |
|---|---|---|
| `FLARE_RECORD_DB` | `getData()`, `get_database_info()`, `update_database()`, and `build_database()` / `download_database()` when no `output_path` is given. The bundled snapshot is not copied to this path, so the file must already exist. | `~/.flare_record/flares.db` |
| `FLARE_RECORD_EVENTS_JSON` | `flare-record-build` | `data/events.json` |
| `FLARE_RECORD_NOAA_DIR` | `flare-record-build` | `data/noaa_data` |
| `FLARE_RECORD_NCEI_CSV` | `flare-record-build` | the newest report in `data/goes_sciquality/`, if any |

`getData()` reads `FLARE_RECORD_DB` on every call, so you can switch databases inside Python:

```python
import os

os.environ['FLARE_RECORD_DB'] = 'my-study.db'
```

## Errors

All database errors derive from `FlareDatabaseError`, so catching it handles any of them:

| Exception | Raised when |
|---|---|
| `FlareDatabaseError` | Base class. Also raised by `update_database()` when the database cannot be converted or is locked by another operation. |
| `FlareDatabaseNotFoundError` | There is no database file at the path. |
| `FlareDatabaseInvalidError` | The file exists but is not a usable flare database. Has `path` and `reason` attributes. |
| `FlareDatabaseBuildError` | `build_database()` failed. A missing input also raises it as a `FileNotFoundError`. |
| `FlareDatabaseDownloadError` | `download_database()` failed. |

```python
import flare_record as fs

try:
    fs.download_database('https://example.com/flares.db')
except fs.FlareDatabaseDownloadError as e:
    print(e)            # what went wrong, ending with "The existing database at ... was not changed."
    print(e.__cause__)  # the underlying error (for example an httpx exception), if there was one
```

When `build_database()` or `download_database()` fails, the existing database is unchanged and
the message ends with `The existing database at ... was not changed.` or
`Nothing was written to ...`. `FlareDatabaseInvalidError` messages give the reason:

| Problem | Message says |
|---|---|
| Path is a folder | `it is a directory, not a database file` |
| Empty file | `the file is empty (0 bytes), possibly an interrupted build or download` |
| Not a SQLite file | `not a valid SQLite file` |
| SQLite file, but not a flare database | `missing the 'flares' table` |
| Required columns missing | `missing columns: [...]` |
| Table has no rows | `the flares table is empty` |

A filter value `getData()` cannot use raises `ValueError` stating what it expected, for example:

```
getData(timerange='2024-02-30')   ValueError: timerange date '2024-02-30' is not a real date
getData(GOESclass='Z9')           ValueError: GOESclass must look like 'X', 'X1' or 'X1.5', got 'Z9'
getData(source='GOES')            ValueError: source must be one of ['NCEI', 'NOAA', 'SSW'] or a list of them, got 'GOES'
```

## How it works

The bundled snapshot is copied to `~/.flare_record/flares.db` on first use, and
`flare-record-update` adds newer flares to that copy. The snapshot itself is made by the build
step:

1. Read every SSW event from `events.json`, every `XRA` (X-ray flare) line from the NOAA daily
   reports, and every row of the NCEI report.
2. Normalize each record: classes are written in one format (`X1` becomes `X1.0`, `C6,2`
   becomes `C6.2`); NOAA time qualifiers (`B`, `A`, `U`) are dropped; peak and end clock times
   are dated as described in [Timestamps and durations](#timestamps-and-durations); region
   numbers are reduced to 4 digits; rows without a readable class or begin time are skipped;
   SSW entries listed twice are merged.
3. Drop rows identical in every column.
4. Write one indexed `flares` table and a small metadata table to a new SQLite file, check it,
   and move it into place.

`getData()` validates each filter, turns all of them into one parameterized SQL query, and
returns the rows as dicts.

```
flare-record/
├── src/flare_record/
│   ├── __init__.py       the public API
│   ├── query.py          getData() and filter validation
│   ├── update.py         update_database(), flare-record-update
│   ├── setup.py          build_database(), download_database(), flare-record-build
│   ├── metadata.py       get_database_info() and the dataset identifier
│   ├── db.py             locating, validating and initializing the database
│   ├── dedupe.py         merging duplicate SSW entries
│   ├── _lock.py          the cross-process write lock
│   ├── exceptions.py     the exception classes
│   └── data/flares.db    the bundled snapshot
├── tests/
├── .github/workflows/tests.yml
├── CITATION.cff
└── CONTRIBUTING.md
```

## Tests

```bash
pip install -e ".[test]"
pytest
```

The suite has 362 tests. Most build small temporary databases from synthetic SSW, NOAA and NCEI
files in the real formats; no test touches the network or your own database. Three tests check
known flares in the database at `~/.flare_record/flares.db` and are skipped if it does not
exist. `test_safe_replace.py` makes builds and downloads fail in every way it can and checks
that the existing database is unchanged; `test_db_lock.py` runs builds, updates and lock holders
in separate processes.

The GitHub Actions workflow runs the suite on Python 3.9 to 3.13 on Linux, runs the locking
tests on Windows, builds the wheel and source distribution, checks that both contain the bundled
database, and installs the wheel outside the source tree.

## Citation

If you use Flare Record in your research, please cite it using the metadata in
[CITATION.cff](CITATION.cff) (GitHub's "Cite this repository" button reads this file), and
report the `package_version`, `snapshot_date` and `dataset_id` of the data you used (see
[Identifying your data](#identifying-your-data)).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT; see [LICENSE.txt](LICENSE.txt).

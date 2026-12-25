# flare_record

Search SSW, NOAA and NCEI solar flare records from one local database.

**SSW** is the SolarSoft Latest Events archive, hosted by the Lockheed Martin Solar and Astrophysics
Laboratory (LMSAL). **NOAA** is the SWPC daily event reports. **NCEI** is NOAA NCEI's science-quality GOES flare report.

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

No network access is required to query the local database.
The bundled SQLite snapshot contains 189,556 records across
SSW, NOAA and NCEI. Indexed queries allow researchers to
retrieve records directly from their local environment.

This package is separate from the
[`solar-events-dashboard`](https://github.com/thumybanh/solar-events-dashboard)
web API. Both read the same `events.json`, but neither depends on the other:
the API keeps working without this package, and this package works without
the API running.

## Contents

- [Quick start](#quick-start)
- [Trying it in the terminal](#trying-it-in-the-terminal)
- [Updating the data](#updating-the-data)
- [Identifying your data](#identifying-your-data)
- [Query guide](#query-guide)
- [Recipes](#recipes)
- [Filters](#filters)
- [What you get back](#what-you-get-back)
- [API reference](#api-reference)
- [How it works](#how-it-works)
- [Notes on the data](#notes-on-the-data)
- [Configuration](#configuration)
- [Errors](#errors)
- [Tests](#tests)

## Quick start

Requires Python 3.9 or newer. The dependencies, `httpx` and `beautifulsoup4`,
install automatically (they're used only to download and update data).

**1. Install** (into any virtual environment). For research, install an exact release so
the code and the shipped snapshot are the same ones every time, not whatever is on `main`:

```bash
pip install git+https://github.com/thumybanh/flare-record.git@v1.0.0
```

Check what you have with `python -c "import flare_record; print(flare_record.__version__)"`.
Each release ships the snapshot it was built with (v1.0.0: built 2026-11-17, 189,556 flares), so
quote the release number and the date of your last `flare-record-update` when you report results.
To follow the newest code instead, leave off `@v1.0.0`.

For development, clone it and install editable instead:

```bash
git clone https://github.com/thumybanh/flare-record
pip install -e "flare-record[test]"
```

The source is in `src/flare_record/` (the standard `src` layout); you still `import flare_record`.

**2. Query it.** The package ships with a snapshot of the database, so there is nothing
to build or download. The first query copies it to `~/.flare_record/flares.db`
(about 30 MB: SSW, NOAA and NCEI flares up to mid-November 2026):

```python
import flare_record as fs

results = fs.getData(source='NOAA', flareType='x')
print(len(results))            # 281
print(results[0]['goes_class'])  # X2.1
```

**3. Catch up on newer flares** whenever you like, by typing one command in a
terminal. It adds what has been published since your database's newest flare, straight
from SSW, NOAA and NCEI to your own computer:

```bash
flare-record-update
```

Nothing runs on its own: the package is a snapshot and your copy only changes when
you update it. See [Updating the data](#updating-the-data).

**Rebuilding from source data** (optional) replaces your database with one built from
the [`solar-events-dashboard`](https://github.com/thumybanh/solar-events-dashboard)
repo, which holds the source data. Run it from the root of that repo; it reads
`data/events.json` and `data/noaa_data/` (and `data/goes_sciquality/` if present), and
running it from any other folder fails with `Can't find data/events.json` unless you set
the paths, see [Configuration](#configuration):

```bash
flare-record-build
```

```
Loading SSW events from data/events.json...
  50565 events
Loading NOAA flares from data/noaa_data...
  56821 flares
Loading NCEI flares from data/goes_sciquality/sci_xrsf-l2-flrpt_geo_s19950103_e20261003_v1-0-1.csv...
  81581 flares

Wrote 188936 rows to /Users/you/.flare_record/flares.db
```

It replaces your database each time, including any updates you made, so most people
never need it.

## Trying it in the terminal

Start Python with the virtual environment active (any folder works once
the database is built):

```bash
source venv/bin/activate    # the venv you installed into
python
```

Then at the `>>>` prompt:

```python
>>> import flare_record as fs
>>> r = fs.getData(GOESclass='X1', timerange='20240514')
>>> len(r)
6
>>> for x in r:
...     print(x['source'], x['begin_time'], x['goes_class'], x['active_region'])
...
SSW 2024-05-14T02:03:00 X1.7 3664
NOAA 2024-05-14T02:03:00 X1.7 3664
NCEI 2024-05-14T02:03:00 X1.6 3664
SSW 2024-05-14T12:40:00 X1.2 3664
NOAA 2024-05-14T12:40:00 X1.2 3664
NCEI 2024-05-14T12:40:00 X1.2 3664
>>> help(fs.getData)      # every option, in the terminal
>>> exit()
```

If the package code changes, quit Python and start it again; an open
session keeps using the old code.

| You see | Fix |
|---|---|
| `ModuleNotFoundError: No module named 'flare_record'` | Activate the venv you installed into |
| `Can't find data/events.json` from `flare-record-build` | `cd` to the `solar-events-dashboard` root first |
| `FlareDatabaseNotFoundError` or `FlareDatabaseInvalidError` | `cd` to the `solar-events-dashboard` root, run `flare-record-build` |

## Updating the data

The package is a snapshot, so a database built from it falls behind. To catch up
on your own, run this in a terminal:

```bash
flare-record-update
```

```
Updating SSW...
  17 SSW snapshots since 20261012
Updating NOAA...
Updating NCEI...
  downloading sci_xrsf-l2-flrpt_geo_s19950103_e20261027_v1-0-1.csv

SSW: +113 flares
NOAA: +89 flares
NCEI: +81957 flares
```

It continues from your database instead of starting over. Each source is asked
only for flares newer than the newest one you already have (NOAA starts 14 days earlier), so an update takes
seconds to a few minutes, however old your database is. Run it as often as you
like; a second run right after the first adds nothing.

| Source | What it downloads |
|---|---|
| SSW | The archive snapshots from a week before your newest SSW flare. Flares SSW listed more than once are merged into one (see below), and each flare replaces any older version of itself in your database. The week of overlap picks up entries SSW corrected after posting. |
| NOAA | NOAA's daily event reports from 14 days before your newest flare's day to yesterday. The rows of each day whose report was retrieved are replaced; a day whose report is unavailable keeps its rows (see [NOAA's 14-day overlap](#noaas-14-day-overlap)). |
| NCEI | NCEI's current science-quality report (always one whole file). It is added as source `'NCEI'` and replaces the NCEI rows, unless it has fewer flares or lost region numbers, in which case it is refused. |

```bash
flare-record-update --source noaa          # one source
flare-record-update --source ssw noaa    # or several
```

The same from Python:

```python
fs.update_database()                  # all three
fs.update_database('NOAA')            # one
fs.update_database(['SSW', 'NCEI'])
# {'SSW': {'added': 113}, 'NCEI': {'added': 81957}}
```

If one source can't be reached it is left exactly as it was, its error is
reported (`{'NCEI': {'error': '...'}}`, and the command exits with status 1),
and the other sources still update. A source that was interrupted partway keeps what it
received, prints a `PARTIAL:` line, raises a `UserWarning`, and picks up where it stopped on
the next update (see [Identifying your data](#identifying-your-data) for what this means for
`last_updated`).

### NOAA's 14-day overlap

NOAA publishes one report per day, and a report can be late or missing when you update. If the
update started at your newest flare, a day that was unavailable while a later day arrived would
never be asked for again. So each NOAA update re-reads the last `NOAA_OVERLAP_DAYS` (14) days
before your newest NOAA flare and replaces the rows of the days it gets. That repeats no flare
(a day is replaced, not added to), picks up a day that has appeared since, and takes in
corrections to reports you already have.

- **The 14 days are this package's choice, not NOAA's recommendation.** NOAA SWPC documents that
  it regenerates the reports of the previous three days every day to include late additions and
  changes ([solar and geophysical event reports](https://www.swpc.noaa.gov/products/solar-and-geophysical-event-reports));
  the longer window leaves room for a missed update or two.
- **A report that did not arrive is different from a report with no flares.** An empty report
  replaces that day's rows with nothing; an unavailable one leaves them as they were.
- **A gap is reported.** If a day's report is missing but a later one was retrieved, the update
  is *partial*: the flares it did get are kept, a `PARTIAL:` line is printed, a `UserWarning`
  names the missing dates, and `last_updated` for NOAA does not move. The result still looks like
  `{'NOAA': {'added': 3}}`. Run the update again once NOAA has the report; a day NOAA never
  publishes keeps the warning going until it falls out of the 14 days.
- **Days before the overlap are not revisited.** A gap older than 14 days, or a correction NOAA
  makes to a report older than that, is not picked up by updating. Rebuild the database
  (`flare-record-build`) or recover those days by hand.

An update continues from your own database. If you have none, the one that ships with
the package is copied first, so a fresh install can update straight away. Upgrading the
package never replaces your database, so your updates are kept; delete
`~/.flare_record/flares.db` to start again from the newer snapshot that ships with the
new version.

### SSW duplicates

SSW sometimes lists one flare twice, with start times a few minutes apart, or
corrects a start time and lists the flare again. An update merges those, using
the same rule as the dashboard: two entries are one flare when they have the
same GOES class, the same peak time and the same position (SSW's derived
position, ignoring the `( AR )` region number, which only one of the two
entries often has). If the positions differ they are different flares, even
with the same class and peak time. The merged flare is SSW's latest version of
the entry, or the earlier start if SSW kept listing both.

An update stores that position (the `position` column, SSW rows only; it isn't
returned by `getData`) and adds the column to databases built by older versions.
Rows from those older databases have no position, so an update can only match them
by their start and peak time. Duplicates already in an old database, from before the
week an update re-reads, stay until you re-read that stretch of SSW's archive:

```bash
flare-record-update --source ssw --since 20020926   # the whole archive: thousands of pages, slow
flare-record-update --source ssw --since 20240101   # or from a date you pick
```

`fs.update_database('SSW', since='2024-01-01')` does the same. Or rebuild with
`flare-record-build` from the dashboard's `events.json`, which is already merged;
building merges duplicates too. One limit: if SSW has dropped an old version of
an entry from every archive page, an old database can't tell it was a duplicate.

## Identifying your data

The data changes as you update it, so an analysis should say which data it used.
`get_database_info()` describes the database `getData()` reads:

```python
import flare_record as fs

data = fs.getData(source="SSW")
info = fs.get_database_info()
print(info)
```

For the snapshot that ships with the package (pretty-printed):

```python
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
| `package_version` | The installed `flare_record` version (the code, not the data). |
| `snapshot_date` | When the database was first built, ISO 8601 UTC. Updates never change it. `None` if the database predates this record. The shipped snapshot says `'2026-11-17'` (a date only). |
| `dataset_id` | SHA-256 of the flare records, see below. |
| `total_records` | Flares in the database. |
| `sources` | `SSW`, `NOAA` and `NCEI`, each with the four fields below (`records` is 0 and the rest `None` for a source the database doesn't hold). |
| `records` | Flares stored for that source. |
| `last_updated` | When that source last had a **fully successful** refresh (a build or `update_database()`), ISO 8601 UTC. An update that checked everything and found nothing new counts. A failed update, or a partial one (see below), leaves it as it was. `None` if not recorded (the shipped snapshot doesn't say when each source was brought up to date). |
| `earliest_event`, `latest_event` | Begin time of the source's first and last flare. |

Counts, event times and `dataset_id` are computed from the flares themselves; only
`snapshot_date` and `last_updated` are stored (in a small `flare_record_meta` table inside
the database file, so they stay with the file when you copy it). Dates that can't be known,
such as for a database made before this existed, are `None`, never guessed.

**What `last_updated` does and doesn't say.** It is the last time the update for that source
ran to the end. If NOAA's download stops partway or leaves a gap (a missing day with a later one
retrieved), or some SSW archive snapshots can't be fetched, the flares that did arrive are kept, a `PARTIAL:` line is printed, a `UserWarning` is
raised, and `last_updated` stays at its previous value until a later update completes. The
result of `update_database()` keeps its usual shape (`{'NOAA': {'added': 3}}`). It does not
promise that SSW, NOAA or NCEI themselves are complete or error-free; it only records when
this package last finished reading them.

**Three different "versions".** `package_version` is the software. `snapshot_date` is when
the database was first built. `last_updated` is per source and moves each time you run
`update_database()`. Updating a database changes `last_updated` but keeps `snapshot_date`.

**`dataset_id`** is a SHA-256 over every flare record: `source`, `begin_time`, `peak_time`,
`end_time`, `goes_class`, `goes_family`, `goes_magnitude`, `active_region` and `position`,
sorted by those fields, one JSON line per record (`null` for a missing value), after the text
`flare_record-dataset-v1`. Row order and ids don't matter; a flare stored twice counts twice.
Timestamps don't count, so an update that changes no flare leaves it as it was, and any
change to a record changes it. A database without a `position` column is treated as having
it empty. It is computed on each call (about 0.7 s for the shipped snapshot) and never during `getData()`.

**For reproducible research:**

- Put `package_version`, `snapshot_date` and `dataset_id` in your paper or notebook.
- Keep a copy of the database file you analysed (`cp ~/.flare_record/flares.db my-study.db`) and
  archive it with your results. To use it later, set `FLARE_RECORD_DB=my-study.db`. This also
  stops `flare-record-update` from changing the data under you.
- Install an exact release (`@v1.0.0`) so the code and the shipped snapshot match.

The identifier lets anyone check that their data is the same as yours (run
`get_database_info()` and compare). It does **not** bring the data back: it is a fingerprint,
not an archive, so if you didn't keep the file, an older state can't be rebuilt from it.

## Query guide

Copy any of these into Python after `import flare_record as fs`. Output is
from the snapshot that ships with the package (built 2026-11-17), shortened with `...`.

### One filter

```python
# Every X-class flare NOAA has recorded
fs.getData(source='NOAA', flareType='x')         # 281 flares

# Everything from every source on one day
fs.getData(timerange='20240514')                  # 24 flares: 11 SSW, 6 NOAA, 7 NCEI

# Only SSW, or two sources named explicitly (leaving source out means every source in the database)
fs.getData(source='ssw', timerange='20240514')  # 11 flares
fs.getData(source=['NOAA', 'SSW'], timerange='20240514')  # 17 flares

# Every flare in the database
fs.getData()                                      # 189,556 flares
```

### Dates: a year, a month, a day, a range, or a time window

```python
fs.getData(flareType='x', timerange='2024')       # 157 flares, all of 2024
fs.getData(flareType='x', timerange='2024-05')    # 62 flares, May 2024
fs.getData(timerange=('2024-05-10', '2024-05-11'))  # both days, inclusive

from datetime import datetime
fs.getData(timerange=(datetime(2024, 5, 14, 12), datetime(2024, 5, 14, 18)))
```

```
SSW    2024-05-14T12:40:00  X1.2  AR 3664
NOAA   2024-05-14T12:40:00  X1.2  AR 3664
NCEI   2024-05-14T12:40:00  X1.2  AR 3664
SSW    2024-05-14T15:16:00  C9.7  AR 3664
NOAA   2024-05-14T15:16:00  C9.6  AR 3664
...    (12 flares)
```

### GOES class: a family, a bin, or an exact class

```python
fs.getData(GOESclass='X')                         # every X flare (same as flareType='x')
fs.getData(GOESclass='X1', timerange='202405')    # 39 flares: X1.0 through X1.9
fs.getData(GOESclass='X1.0', source='NOAA', timerange=('1996', '2002'))  # exactly X1.0
```

```
NOAA   1998-04-27T08:55:00  X1.0  AR 8210
NOAA   1998-08-24T21:50:00  X1.0  AR 8307
NOAA   1998-11-24T02:07:00  X1.0  AR None
NOAA   2000-06-18T01:52:00  X1.0  AR 9033
NOAA   2000-07-11T12:12:00  X1.0  AR 9077    <- NOAA wrote this one as "X1"
...    (8 flares)
```

### One active region, all sources side by side

```python
fs.getData(activeRegion=13664, flareType='x')     # 34 flares
```

```
SSW    2024-05-08T04:37:00  X1.0  AR 3664
NOAA   2024-05-08T04:37:00  X1.0  AR 3664
NCEI   2024-05-08T04:37:00  X1.0  AR 3664
NCEI   2024-05-08T21:07:00  X1.0  AR 3664
SSW    2024-05-08T21:08:00  X1.0  AR 3664
NOAA   2024-05-08T21:08:00  X1.0  AR 3664
...
```

`13664`, `3664`, `'13664'` and `'AR3664'` all find the same region.

### Everything combined

```python
fs.getData(GOESclass='X1', source='NOAA', timerange='20240514', activeRegion='AR3664')
```

```
NOAA   2024-05-14T02:03:00  X1.7  AR 3664
NOAA   2024-05-14T12:40:00  X1.2  AR 3664
```

## Recipes

Results are plain Python lists of dicts, so ordinary Python is enough.
Each recipe below runs as written after `import flare_record as fs`.

### Count flares

```python
from collections import Counter

# By class family
may = fs.getData(timerange='202405', source='NOAA')
Counter(r['goes_class'][0] for r in may)
# {'C': 235, 'M': 122, 'X': 21}

# By source
Counter(r['source'] for r in fs.getData(flareType='x', timerange='2024'))
# {'SSW': 51, 'NOAA': 54, 'NCEI': 52}

# By year
x_flares = fs.getData(source='NOAA', flareType='x', timerange=('2020', '2025'))
sorted(Counter(r['begin_time'][:4] for r in x_flares).items())
# [('2021', 2), ('2022', 7), ('2023', 13), ('2024', 54), ('2025', 18)]
```

### Find the biggest flare

```python
# Within one family, the number after the letter is enough
max(fs.getData(flareType='x', source='NOAA'), key=lambda r: float(r['goes_class'][1:]))
# {'source': 'NOAA', 'begin_time': '2001-04-02T21:32:00', ..., 'goes_class': 'X20.0', 'active_region': 9393}

# Across families, rank the letter first (A < B < C < M < X)
def strength(r):
    return 'ABCMX'.index(r['goes_class'][0]), float(r['goes_class'][1:] or 0)

max(fs.getData(activeRegion=3664), key=strength)
# {'source': 'SSW', 'begin_time': '2024-05-14T16:46:00', ..., 'goes_class': 'X8.7', 'active_region': 3664}
```

### Combine several families

`flareType` takes one family per call, so combine calls and re-sort:

```python
m_and_x = fs.getData(timerange='202405', flareType='m') + fs.getData(timerange='202405', flareType='x')
m_and_x.sort(key=lambda r: r['begin_time'])
```

### Flare duration

```python
from datetime import datetime

def duration_minutes(r):
    if r['end_time'] is None:
        return None
    begin = datetime.fromisoformat(r['begin_time'])
    end = datetime.fromisoformat(r['end_time'])
    return (end - begin).total_seconds() / 60

flare = fs.getData(source='NOAA', GOESclass='X8.7', timerange='2024')[0]
duration_minutes(flare)    # 16.0
```

### Compare the catalogs side by side

Group rows by begin time to see where SSW, NOAA and NCEI agree:

```python
from collections import defaultdict

by_start = defaultdict(dict)
for r in fs.getData(flareType='x', timerange='202405'):
    by_start[r['begin_time']][r['source']] = r['goes_class']

for start, classes in by_start.items():
    print(start, classes)
```

```
2024-05-03T02:11:00 {'SSW': 'X1.7', 'NOAA': 'X1.6', 'NCEI': 'X1.6'}
2024-05-05T05:47:00 {'SSW': 'X1.3', 'NOAA': 'X1.3', 'NCEI': 'X1.3'}
2024-05-05T11:41:00 {'SSW': 'X1.3', 'NOAA': 'X1.2', 'NCEI': 'X1.2'}
2024-05-06T05:38:00 {'SSW': 'X4.5', 'NOAA': 'X4.5', 'NCEI': 'X4.4'}
...
```

```python
# Flares where the catalogs give different classes (10 of the 23 start times in May 2024)
{start: c for start, c in by_start.items() if len(set(c.values())) > 1}
```

This pairs flares only when the sources give the *exact same* begin
time. They sometimes differ by a minute or more (NCEI began one X1.0 on
2024-05-08 at 21:07, a minute before SSW and NOAA), so a flare that shows
up under one source only may still be in the others with a slightly
different time.

### Save to CSV

```python
import csv

results = fs.getData(flareType='x', timerange='2024')
with open('x_flares_2024.csv', 'w', newline='') as f:
    writer = csv.DictWriter(f, fieldnames=results[0].keys())
    writer.writeheader()
    writer.writerows(results)
```

```
source,begin_time,peak_time,end_time,goes_class,active_region
SSW,2024-02-09T12:53:00,2024-02-09T13:14:00,2024-02-09T13:31:00,X3.4,3575
NOAA,2024-02-09T12:53:00,2024-02-09T13:14:00,2024-02-09T13:32:00,X3.3,3575
...
```

### Use with pandas

pandas isn't required, but if you have it, any result becomes a table:

```python
import pandas as pd

df = pd.DataFrame(fs.getData(flareType='x', timerange='2024'))
df['begin_time'] = pd.to_datetime(df['begin_time'])
df.to_csv('x_flares_2024.csv', index=False)
```

## Filters

`getData(source=None, timerange=None, flareType=None, GOESclass=None, activeRegion=None)`

| Parameter | What it filters | Examples |
|---|---|---|
| `source` | Which catalog | `'NOAA'`, `'SSW'`, `'NCEI'` (after an [update](#updating-the-data)), `['NOAA', 'SSW']` (a list, tuple or set) |
| `timerange` | When the flare began | `'2024'`, `'202405'`, `'20240514'`, `'2024-05-14'`, `('20240501', '20240531')` |
| `flareType` | Class family | `'a'`, `'b'`, `'c'`, `'m'`, `'x'` (or uppercase) |
| `GOESclass` | Family, class bin, or exact class | `'X'`, `'X1'`, `'X1.0'`, `'C1.23'` |
| `activeRegion` | NOAA active region | `13664`, `'3664'`, `'AR13664'` |

- Every filter is optional. With none, you get every row in the database.
- Filters combine with AND: a flare must pass all of them.
- Text is case-insensitive and extra spaces are ignored (`' noaa '` works).
- Filters that can't both be true, like `flareType='m'` with
  `GOESclass='X1'`, return `[]`, not an error.
- Values that don't make sense raise `ValueError` (see [Errors](#errors)).

### `timerange`

| You pass | It means |
|---|---|
| `'2024'` | All of 2024 |
| `'202405'`, `'2024-05'` or `'2024/05'` | All of May 2024 |
| `'20240514'`, `'2024-05-14'` or `'2024/05/14'` | All of that day |
| `datetime.date(2024, 5, 14)` | All of that day |
| `datetime.datetime(2024, 5, 14, 12, 0)` | That exact minute |
| `(start, end)` using any of the above | From the start of `start` to the end of `end` |

So `('202405', '202406')` is May 1 00:00 through June 30 23:59:59, and
`(datetime(2024, 5, 14, 12), datetime(2024, 5, 14, 18))` is a six-hour
window. Timezone-aware datetimes are converted to UTC; plain ones are
treated as UTC.

**A flare matches if it _began_ inside the range.** A flare that began at
23:50 on May 13 and peaked on May 14 is not in `timerange='20240514'`.

Impossible dates (`'20240231'`), a start after the end, and anything that
isn't a date (`20240514` as an int, `'20240514 1200'`) raise `ValueError`.

### `GOESclass`

| You pass | It matches |
|---|---|
| `'X'` | The whole X family (same as `flareType='x'`) |
| `'X1'` | The X1 bin: X1.0, X1.1 … X1.9 |
| `'X10'` | X10.0 … X10.9 |
| `'X1.0'` | Exactly X1.0, including old NOAA records written `X1` |
| `'C1.2'` | C1.2, and two-decimal NOAA classes that round to it (`C1.17`, `C1.21`) |
| `'C1.23'` | Exactly C1.23 |

Classes are matched at the precision you type. `'X1,0'` (comma) works too.

### `activeRegion`

NOAA started reusing 4-digit region numbers in 2002, so region 13664 is
often written 3664. Both sources are stored as the 4-digit number, and the
filter accepts either: `13664`, `3664`, `'13664'`, `'AR3664'`, `'ar 13664'`.
Flares without a recorded region (`active_region` is `None`) never match.

## What you get back

A list of dicts, sorted by `begin_time`:

```python
{
    'source': 'SSW',                   # 'SSW', 'NOAA' or 'NCEI'
    'begin_time': '2015-08-05T21:26:00',  # UTC
    'peak_time': '2015-08-05T21:29:00',   # UTC, or None
    'end_time': '2015-08-05T21:29:00',    # UTC, or None
    'goes_class': 'B7.1',                 # always 'X1.0' style, see below
    'active_region': 2396,                # 4-digit NOAA number, or None
}
```

Times are ISO strings, so they sort and compare correctly as text. Use
`datetime.fromisoformat(r['begin_time'])` to get a `datetime`. When a peak
or end time falls after midnight, it's already on the next day's date.

The same flare usually appears twice, once per source. The sources can
differ slightly on class or times (on 2024-05-10 at 06:27, NOAA says X3.9
and SSW says X4.0), so each row is kept as its source reported it.

## API reference

Everything below is available after `import flare_record as fs`.

| Name | What it does |
|---|---|
| `getData(...)` | Query the database. See [Filters](#filters). |
| `build_database(events_json_path, noaa_data_dir, output_path=None, ncei_csv_path=None)` | Build the database from source files |
| `download_database(url, output_path=None)` | Download a pre-built database file |
| `update_database(sources=None, output_path=None)` | Bring the database up to date from the sources |
| `get_database_info()` | Describe the database: version, snapshot date, dataset identifier, per-source counts and update times |
| `FlareDatabaseError` | Base class for database errors |
| `FlareDatabaseNotFoundError` | No database file at the path |
| `FlareDatabaseInvalidError` | File exists but can't be used |
| `__version__` | Package version, e.g. `'1.0.0'` |

Plus two terminal commands, `flare-record-build` and `flare-record-update`.

### `getData(source=None, timerange=None, flareType=None, GOESclass=None, activeRegion=None)`

Returns a list of dicts sorted by begin time (see
[What you get back](#what-you-get-back)). Every argument is optional; see
[Filters](#filters) for what each one accepts. Raises `ValueError` for an
unusable filter value and `FlareDatabaseError` if the database is missing
or broken.

### `build_database(events_json_path, noaa_data_dir, output_path=None, ncei_csv_path=None)`

Python version of `flare-record-build`. Reads the SSW `events.json` and
the folder of NOAA `YYYYMMDDevents.txt` files, writes a fresh database, and
returns its path. Any database already at that path is deleted first.
`ncei_csv_path` (optional) adds the flares of an NCEI science-quality report as source `'NCEI'`.

```python
fs.build_database('data/events.json', 'data/noaa_data')
# PosixPath('/Users/you/.flare_record/flares.db')
```

`output_path` writes somewhere other than the default, which is handy for
keeping a second copy, e.g. a snapshot before the source data changes:

```python
fs.build_database('data/events.json', 'data/noaa_data', output_path='flares-2026-10.db')
```

To query a copy like that, see [Configuration](#configuration).

### `download_database(url, output_path=None)`

Downloads a pre-built `flares.db` file from `url` to the default database
location (or `output_path`) and returns its path, so you can skip the build
step and don't need the source data.

```python
fs.download_database('https://example.com/flares.db')
```

A snapshot already ships with the package, so you only need this for a database
hosted somewhere else.
The download replaces any database already at that path. The file isn't
checked during download, but the next `getData()` call checks it and raises
`FlareDatabaseInvalidError` if the download was incomplete or wasn't a
database.

### `update_database(sources=None, output_path=None, since=None)`

Python version of `flare-record-update`; see
[Updating the data](#updating-the-data). `sources` is `'SSW'`, `'NOAA'`,
`'NCEI'` or a list of them (case doesn't matter); leave it out for all three.
`since` (a date such as `'20240514'` or `'2024-05-14'`) makes the SSW update
re-read its archive from that date; it raises `ValueError` if `sources` doesn't
include SSW. Returns `{source: {'added': n}}`, or `{source: {'error': message}}` for a
source that failed, where `n` is the net change in that source's rows.
Raises `ValueError` for an unknown source and `FlareDatabaseError` if the
database is missing or broken.

### `get_database_info()`

Returns a dict describing the database `getData()` reads (the one `FLARE_RECORD_DB` names,
else `~/.flare_record/flares.db`); fields are defined in
[Identifying your data](#identifying-your-data). Changes nothing in the database, works on
read-only files, and raises the same errors as `getData()` for a missing or broken one.
Everything in it is read in one SQLite transaction, so the counts, dates and identifier
always describe the same state of the file, even if an update runs at the same moment.

### `flare-record-build`

Terminal command that calls `build_database()` with paths taken from
environment variables, or `data/events.json` and `data/noaa_data` in the
current folder. Takes no arguments. See [Configuration](#configuration).
If `FLARE_RECORD_NCEI_CSV` is set, or `data/goes_sciquality/` holds an NCEI
report, its flares are added too.

### `flare-record-update`

Terminal command that calls `update_database()`; `--source` limits it to the
sources named, and `--since YYYYMMDD` re-reads SSW's archive from a date. See [Updating the data](#updating-the-data).

## How it works

```
 snapshot inside the package ──copied on first use──┐
                                                    ├──> ~/.flare_record/flares.db ──> getData(...) ──> list of dicts
 SSW, NOAA, NCEI ──> flare-record-update ─────────┘    SQLite, one table             filter with SQL
   (new flares only, when you type it)                                                  (every query)
```

The package ships with a snapshot of the database. The first query copies it to your own
`~/.flare_record/flares.db`, and `flare-record-update` adds newer flares to that copy.
The snapshot is built by the steps below, from the dashboard's data
(`data/events.json`, `data/noaa_data/*.txt`, `data/goes_sciquality/`), and
`flare-record-build` runs them again if you want a database from source data.

**Build step** (`flare-record-build`, code in `src/flare_record/setup.py`; this is how the shipped snapshot is made):

1. Reads every SSW event from `data/events.json` and every `XRA` (X-ray
   flare) line from the `data/noaa_data/YYYYMMDDevents.txt` files. Other
   files in that folder are ignored.
2. Cleans each row:
   - Classes are rewritten in one format: `X1` becomes `X1.0`, `C6,2`
     becomes `C6.2`, `a3.7` becomes `A3.7`. Two-decimal classes keep both
     decimals (`C1.23`). The number is also stored separately so class
     bins can be searched as numbers.
   - NOAA times with a qualifier letter (`B1800` = began before 18:00,
     `A` = after, `U` = uncertain) keep the time and drop the letter.
   - Peak and end times earlier than the begin time are moved to the next day.
   - Region numbers are reduced to 4 digits.
   - Rows without a readable class or begin time are skipped.
3. Drops rows that are identical in every column (some NOAA files repeat
   a line).
4. Writes everything to a fresh SQLite file with one `flares` table and
   indexes on source, begin time, class, family and region.

**Query step** (`getData`, code in `src/flare_record/query.py`):

1. Checks each filter and turns it into a SQL condition, e.g.
   `GOESclass='X1'` becomes `goes_family = 'X' AND goes_magnitude >= 1 AND goes_magnitude < 2`.
2. Checks that the database file exists and has the right table and
   columns (`src/flare_record/db.py`).
3. Runs one query with all conditions joined by AND and returns the rows as
   dicts. Values are passed as SQL parameters, never pasted into the query.

**Files:**

```
flare-record/
├── pyproject.toml
├── README.md
├── LICENSE.txt
├── src/
│   └── flare_record/        the package (what `import flare_record` loads)
│       ├── __init__.py          what `import flare_record` exposes
│       ├── query.py             getData() and filter checks
│       ├── setup.py             build_database(), download_database(), flare-record-build
│       ├── update.py            update_database(), flare-record-update
│       ├── metadata.py          get_database_info(); the metadata table and the dataset identifier
│       ├── dedupe.py            merges SSW entries that list one flare twice
│       ├── db.py                finds and validates the database file; copies the shipped snapshot
│       ├── exceptions.py        FlareDatabaseNotFoundError, FlareDatabaseInvalidError
│       └── data/flares.db       the snapshot that ships with the package
├── tests/                   test_query.py, test_update.py, test_dedupe.py, test_bundled.py, test_database_info.py, test_rename.py
└── docs/how-it-works.svg    the diagram at the top
```

## Notes on the data

The snapshot that ships with the package, built on 2026-11-17:

| | SSW | NOAA | NCEI |
|---|---|---|---|
| Rows | 50,579 | 56,804 | 82,173 |
| First flare | 2002-09-26 | 1996-07-31 | 1995-01-03 |
| Last flare | 2026-11-16 | 2026-11-16 | 2026-11-15 |
| Rows with no active region | about 11,300 | about 15,500 | about 44,800 |

Things that can look surprising:

- **Old NOAA class formats.** NOAA reports from 1997–2002 sometimes write
  `X1`, `C1.23` or `C6,2`. They're stored as `X1.0`, `C1.23` and `C6.2`.
- **Three NOAA flares have no magnitude.** On 1999-12-21 NOAA recorded
  three flares as just `C`. Only `flareType='c'` or `GOESclass='C'` finds them.
- **Some classes are below 1**, like `C0.9` or `M0.9`, and one NOAA
  flare on 2019-08-18 is `A0.0`. That's what the source files say.
  `GOESclass='C'` includes `C0.9`; `GOESclass='C1'` does not.
- **Near-duplicate NOAA rows.** NOAA sometimes lists the same flare twice
  with slightly different details: one line missing the active region, start
  times a minute or more apart, or different end times (e.g. AR 13664, X1.0
  at 2024-05-08 21:08). Only rows identical in every column are removed, so
  both stay, kept as NOAA published them. In the October 2026 data that is 21
  flares out of about 56,500 (0.04%) that share a class and peak time and
  whose regions agree or are missing on one line.
- **Lowercase SSW classes.** SSW wrote some 2006–2009 A-class flares
  in lowercase (`a3.7`). They're included as `A3.7`.

## Configuration

| Environment variable | Used by | Default |
|---|---|---|
| `FLARE_RECORD_DB` | `getData()`, `update_database()`, `flare-record-build`, and `build_database()` / `download_database()` when no `output_path` is given. When set, the shipped snapshot is not copied there, so the file must already exist | `~/.flare_record/flares.db` |
| `FLARE_RECORD_EVENTS_JSON` | `flare-record-build` | `data/events.json` under the current folder |
| `FLARE_RECORD_NOAA_DIR` | `flare-record-build` | `data/noaa_data` under the current folder |
| `FLARE_RECORD_NCEI_CSV` | `flare-record-build` | the newest report in `data/goes_sciquality/`, if there is one |

To build from outside the repo root:

```bash
FLARE_RECORD_EVENTS_JSON=/path/to/events.json \
FLARE_RECORD_NOAA_DIR=/path/to/noaa_data \
flare-record-build
```

To keep the database somewhere else (`~` works):

```bash
export FLARE_RECORD_DB=~/data/flares.db
```

`getData()` reads `FLARE_RECORD_DB` on every call, so you can switch
databases from inside Python:

```python
import os

os.environ['FLARE_RECORD_DB'] = 'flares-2026-10.db'
len(fs.getData())               # rows in the snapshot
del os.environ['FLARE_RECORD_DB']
len(fs.getData())               # back to ~/.flare_record/flares.db
```

From Python, `fs.build_database('data/events.json', 'data/noaa_data')` does the
same as the command and returns the path it wrote (see
[API reference](#api-reference)).

## Errors

Database problems raise errors that include the fix:

```python
import flare_record as fs

try:
    results = fs.getData(source='NOAA')
except fs.FlareDatabaseNotFoundError:
    ...  # no database yet: run flare-record-build
except fs.FlareDatabaseInvalidError:
    ...  # database is a folder, empty, corrupted, or from an older version: rebuild it
```

Both inherit from `fs.FlareDatabaseError`, so you can catch that one to
handle any database problem.

| Problem | Message says |
|---|---|
| No file at the path | `No flare database found at ...` |
| Path is a folder | `it is a directory, not a database file` |
| Empty file | `the file is empty (0 bytes), possibly an interrupted build or download` |
| Not a SQLite file | `not a valid SQLite file` |
| SQLite file, but not a flare database | `missing the 'flares' table` |
| Built by an older version | `missing columns: [...]` — rebuild with `flare-record-build` |
| Table has no rows | `the flares table is empty` |

A value `getData()` can't use raises `ValueError` saying what it expected,
instead of quietly returning an empty list:

```
getData(timerange='2024-02-30')
    ValueError: timerange date '2024-02-30' is not a real date
getData(timerange=('20240515', '20240501'))
    ValueError: timerange start '20240515' is after end '20240501'
getData(GOESclass='Z9')
    ValueError: GOESclass must look like 'X', 'X1' or 'X1.5', got 'Z9'
getData(source='GOES')
    ValueError: source must be one of ['NCEI', 'NOAA', 'SSW'] or a list of them, got 'GOES'
getData(activeRegion='abc')
    ValueError: activeRegion must be a region number like 13664 or 'AR3664', got 'abc'
getData(flareType='z')
    ValueError: flareType must be one of ['A', 'B', 'C', 'M', 'X'], got 'z'
getData(timerange=20240514)
    ValueError: timerange dates must look like '2024', '202405', '20240514' or '2024-05-14', or be a date/datetime, got 20240514
getData(timerange=('2024',))
    ValueError: timerange must be one date or a (start, end) pair, got 1 items: ('2024',)
```

## Tests

From the repo root:

```bash
pip install -e ".[test]"
pytest
```

```
226 passed in 4.1s
```

Most tests build a small throwaway database from made-up SSW and NOAA
files in the real formats, so they also test the build step. Three tests
check known flares in your real database and are skipped if
`~/.flare_record/flares.db` doesn't exist.

## License

Flare Record is distributed under the MIT License.
See [LICENSE.txt](LICENSE.txt) for details.

Solar flare records obtained from SSW, NOAA/SWPC
and NOAA/NCEI remain subject to their respective
providers' terms and attribution requirements.

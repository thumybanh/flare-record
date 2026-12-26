# Contributing to Flare Record

Thank you for helping improve Flare Record. This file explains how to set up a development
environment, run the tests and propose changes, and what to take care of when a change touches
the scientific data.

## Development environment

Flare Record supports Python 3.9 and newer. Clone the repository and install it in editable
mode, with the test dependencies, in a virtual environment:

```bash
git clone https://github.com/thumybanh/flare-record
cd flare-record
python -m venv .venv
source .venv/bin/activate          # on Windows: .venv\Scripts\activate
pip install -e ".[test]"
```

The package lives in `src/flare_record/`; tests are in `tests/`. The only runtime dependencies
are `httpx` and `beautifulsoup4`. Please do not add new runtime dependencies without discussing
them in an issue first.

## Running the tests

```bash
pytest
```

The tests build small temporary databases from synthetic source files and never touch the
network. Three tests read the database at `~/.flare_record/flares.db` and are skipped if it
does not exist. To run them without touching your own database, point `HOME` at a temporary
folder holding a copy of the bundled snapshot, as the CI workflow does:

```bash
export HOME="$(mktemp -d)"
mkdir -p "$HOME/.flare_record"
cp src/flare_record/data/flares.db "$HOME/.flare_record/flares.db"
pytest
```

GitHub Actions runs the same suite on Python 3.9 to 3.13 for every pull request, runs the
locking tests on Windows, and builds and installs the distributions
(`.github/workflows/tests.yml`).

## Using temporary databases in tests

- Write every database a test creates under pytest's `tmp_path`.
- Never let a test read or write `~/.flare_record/flares.db` or the bundled
  `src/flare_record/data/flares.db`. Redirect `HOME` and `FLARE_RECORD_DB` (see the `isolated`
  fixtures in `tests/test_safe_replace.py` and `tests/test_db_lock.py`) and pass `output_path`
  explicitly.
- Replace network access with fakes: monkeypatch the fetch functions in `update.py`, or serve
  downloads through `httpx.MockTransport`.
- A test that changes a database should check that nothing else changed, for example by
  comparing SHA-256 checksums before and after.

## Reporting bugs

Open an issue at https://github.com/thumybanh/flare-record/issues and include:

- the Flare Record version (`python -c "import flare_record; print(flare_record.__version__)"`),
  your Python version and operating system;
- the output of `fs.get_database_info()`, which identifies the data you were using;
- the code you ran, what you expected and what happened, including the full error message.

For a suspected data problem (a wrong class, time or region), give the catalog, the record's
`begin_time` and, if you can, the line in the original SSW, NOAA or NCEI source that you believe
differs.

## Submitting pull requests

1. Create a branch from `main`.
2. Keep each pull request focused on one change, and add or update tests that fail without it.
3. Keep public function signatures and documented behavior compatible, and keep Python 3.9
   support.
4. Run `pytest` and `git diff --check` before pushing.
5. Update `README.md` when behavior visible to users changes.
6. Describe in the pull request what changed and why, and how you tested it.

## Protecting scientific data integrity

Flare Record's purpose is to give researchers each catalog's records as the catalog published
them. Please:

- Do not modify the bundled database (`src/flare_record/data/flares.db`) in a pull request
  unless the pull request is specifically a new snapshot. A new snapshot must be built with
  `build_database()` from identified source files, and its `snapshot_date`, `dataset_id`, record
  counts and the source versions used must be stated in the pull request.
- Do not remove, correct, rescale or filter records automatically. In particular, classes are
  not converted between the operational and science-quality GOES calibrations, and no duration
  limit is applied. Problems in the data are documented in the README ("Data quality and
  limitations") and left for users to handle explicitly.
- Do not change parsing, duplicate merging, update or query logic in a way that silently changes
  which records are stored or returned.

## Documenting changes to scientific processing

A change that alters which records are stored, or their values, is a change to the scientific
processing. Such a pull request must:

- explain the reason, with examples of affected records and, where relevant, the source
  documentation or publication that supports it;
- report its effect on the bundled snapshot or a test build: record counts per catalog before and
  after, and whether `dataset_id` changes;
- add tests that pin the new behavior on representative records;
- update the README sections that describe the processing ("How it works", "Updating the data",
  "Data quality and limitations").

Changes of this kind change `dataset_id` for newly built databases, so they are released in a new
version and noted in the release notes.

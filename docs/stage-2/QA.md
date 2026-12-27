# Running the checks locally (Stage 2, QA)

Everything CI runs (`.github/workflows/ci.yml`) can be run by hand, in the same order. CI itself has not been run by
GitHub yet; see the end of this file for what that means.

## One-time setup

- Python: the project `.venv` (Python 3.14). `pip install -r requirements.txt`. For the linter: `pip install -r requirements-dev.txt`
  (ruff is pinned there; install it in a separate venv if you do not want it in the project one).
- PostgreSQL 17 with a **throw-away test database** whose name contains `test`. The role that owns it must not be a
  superuser (a superuser skips row-level security and the isolation tests would prove nothing).
  `DATABASE_URL_TEST=postgresql://<role>:<password>@localhost:5432/<db_with_test_in_name>`. The tests drop and recreate
  everything in that database, and refuse to run against a name without `test` in it. Never point it at the live `frequency` database.
- Node.js (the dev machine runs 26) and `cd frontend && npm ci`.

## The checks

```
# Backend (about 2 minutes). The two SPOTIPY values only have to exist: tests/test_api.py reads them and nothing is sent
# anywhere. Without a .env file (every fresh checkout and CI) that one test fails if they are missing (finding N-6).
export DATABASE_URL_TEST=...            # see above
export SPOTIPY_CLIENT_ID=dummy SPOTIPY_CLIENT_SECRET=dummy
python -m pytest -q tests

# Lint (rules F, E9, B; configuration in ruff.toml)
ruff check .

# Frontend
cd frontend && npx tsc --noEmit && npx vitest run && npm run build && npm audit --audit-level=high

# Recommendation quality (needs the owner's real cache, so it is NOT part of CI; run before and after any scoring change).
# --check only compares; running without it overwrites tools/evaluation_baseline.json.
python tools/evaluate.py --cache /path/to/cache --check
```

## Several people or agents on one machine

Each one needs its **own** test database (for example `frequency_test_a`, `frequency_test_b`) and its own `DATABASE_URL_TEST`.
Two test runs on one database truncate each other's tables, and a worker left over from an earlier run keeps polling that
database with an encryption key no later run has, which makes every later run fail with "can't be decrypted" (N-4).

Look for leftover workers with

```
ps -eo pid,ppid,etime,command | grep 'frequency.worker' | grep -v grep
```

Do not grep for `python -m frequency`: on macOS the interpreter runs as `.../Python.app/Contents/MacOS/Python`
(capital P), so that pattern matches nothing and a clean-looking result proves nothing. A worker whose parent is `1` is
an orphan; one whose parent is a live pytest belongs to somebody's running tests. Stop an orphan by its exact PID.

The end-to-end tests (`tests/test_e2e.py`) now end every worker they start (and its pipeline children) in teardown, pass
or fail, on Ctrl-C, and on SIGTERM to pytest. `kill -9` of pytest itself cannot be caught; orphans from that are the
case above.

## Local web page with live reload (`npm run dev`)

`npm run dev` serves the page on Vite's port and forwards `/api` and `/img` to `dashboard.py` on port 8050. The
dashboard refuses a request whose `Origin` is not its own page (finding #11). Vite rewrites the `Host` header to the
dashboard's, but leaves the page's `Origin`, so **reads work and POSTs (starting a re-dig) are refused with 403** unless the page's
origin is listed when the dashboard is started:

```
FREQUENCY_ALLOWED_ORIGINS=http://127.0.0.1:5173 python dashboard.py
```

(5173 is Vite's default port; use the port Vite prints.) Checked on 26 Dec 2026 with Vite 8.4.6 in front of a stub that mounts
`dashboard.Handler`: the dashboard saw `Host: 127.0.0.1:<its own port>` and `Origin: http://127.0.0.1:<vite port>`; GET 200, POST 403 without the
variable, POST 200 with it, and a cross-site `Origin` stayed 403. The comment in `dashboard.py`'s docstring (and in
`tests/test_dashboard_guard.py`) that the proxy "keeps the page's own Host" is therefore wrong.

## What CI does and does not prove

- Jobs: `backend` (Postgres 17 service, pytest), `lint` (ruff), `frontend` (tsc, vitest, build, `npm audit --audit-level=high`).
- `tools/evaluate.py --check` is not in CI: its baseline is recorded on the owner's private listening data. `tests/test_evaluate.py`
  (part of the backend job) covers the harness on synthetic data with a known answer.
- The workflow has been validated as YAML and every command in it was run locally in the same order on a clean clone with a
  fresh virtual environment, but GitHub has not executed it. The Python version (3.14), the Node version (26) and the
  action versions (`checkout@v4`, `setup-python@v5`, `setup-node@v4`) are the things most likely to need a change on the first real run.

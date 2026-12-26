"""Test setup: every test runs against the disposable test database (DATABASE_URL_TEST), rebuilt from the
migrations once per session and emptied before each test. No test makes a real provider request: the
`no_network` guard below fails any attempt to open an outside connection."""
import os
import shutil
import socket
import sys
import tempfile
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Isolation from a live install. This must happen before `frequency` is imported (settings read the environment)
# and every subprocess a test starts inherits it: a throw-away data folder (work folders, uploads, clips, images)
# and a throw-away encryption key. Job ids restart at 1 in the test database, so without this a test's
# "job-1" folder would be the real job-1 folder.
TEST_DATA = Path(tempfile.mkdtemp(prefix="frequency-test-data-"))
os.environ["FREQUENCY_DATA_DIR"] = str(TEST_DATA)
os.environ["FREQUENCY_SECRET_KEY"] = Fernet.generate_key().decode()
os.environ["FREQUENCY_ALLOW_SIGNUP"] = "1"        # the shipped default is closed (ADR-001); API tests sign up
os.environ.pop("FREQUENCY_SECRET_KEY_PREVIOUS", None)
os.environ.pop("FREQUENCY_CLIP_STORE", None)

from frequency import db, settings  # noqa: E402

assert settings.data_dir().resolve() != (ROOT / "data").resolve(), "tests must not use the live data folder"

TEST_URL = os.environ.get("DATABASE_URL_TEST", "")
SEEDED = {}


@pytest.fixture(scope="session", autouse=True)
def test_database():
    if not TEST_URL:
        pytest.exit("DATABASE_URL_TEST is not set; refusing to run against any other database", 2)
    db.reset(TEST_URL)
    db.migrate(TEST_URL, verbose=False)
    db.use(TEST_URL)
    os.environ["DATABASE_URL"] = TEST_URL      # subprocesses started by tests use it too
    with db.system() as cur:                   # rows the migrations seed, restored before each test
        cur.execute("SELECT * FROM quota_buckets")
        SEEDED["quota_buckets"] = cur.fetchall()
    yield
    db.close_pools()
    shutil.rmtree(TEST_DATA, ignore_errors=True)


@pytest.fixture(autouse=True)
def clean(test_database):
    with db.system() as cur:
        cur.execute("""SELECT string_agg(format('%I', tablename), ', ') AS t FROM pg_tables
                       WHERE schemaname = 'public' AND tablename <> 'schema_migrations'""")
        cur.execute(f"TRUNCATE {cur.fetchone()['t']} RESTART IDENTITY CASCADE")
        for row in SEEDED["quota_buckets"]:
            cols = list(row)
            cur.execute(f"INSERT INTO quota_buckets ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})",
                        list(row.values()))
    yield


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    real = socket.socket.connect

    def guarded(self, addr):
        host = addr[0] if isinstance(addr, tuple) else addr
        if isinstance(host, str) and host not in ("127.0.0.1", "::1", "localhost") and not host.startswith("/"):
            raise RuntimeError(f"test tried to reach {host}: tests must not use live providers")
        return real(self, addr)
    monkeypatch.setattr(socket.socket, "connect", guarded)


def make_user(email="a@example.com", consent=False):
    with db.system() as cur:
        cur.execute("INSERT INTO users (email, password_hash, calibration_consent) VALUES (%s, 'x', %s) RETURNING id",
                    (email, consent))
        return cur.fetchone()["id"]

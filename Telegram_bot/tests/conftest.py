from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db import Database  # noqa: E402
from fsrs_scheduler import make_scheduler  # noqa: E402


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "test.db", tz="Asia/Tehran")
    yield database
    database.close()


@pytest.fixture
def scheduler():
    return make_scheduler(0.9, enable_fuzzing=False)

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bep.config import Settings, load_strategies  # noqa: E402
from bep.db import Repository, create_all, make_engine  # noqa: E402
from bep.engine import Engine  # noqa: E402


import os

PG = os.environ.get("TEST_PG_URL") if os.environ.get("BEP_TEST_ON_PG") == "1" else None


@pytest.fixture
def settings(tmp_path):
    url = PG or f"sqlite:///{tmp_path}/t.db"
    return Settings(database_url=url, _env_file=None, slippage_ticks=0, liquidity_share=1.0, commission_rate=0.05)


@pytest.fixture
def repo(settings):
    eng = make_engine(settings.database_url)
    if PG:
        from sqlalchemy import text
        with eng.begin() as c:
            c.execute(text("drop schema if exists football cascade"))
            c.execute(text("create schema football"))
    create_all(eng)
    return Repository(eng)


@pytest.fixture
def engine(repo, settings):
    return Engine(repo, settings, load_strategies("original"))

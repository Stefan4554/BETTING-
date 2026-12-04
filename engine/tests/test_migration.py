"""Applies the SQL migration to a REAL PostgreSQL server (skipped if none is reachable)
and checks it matches the SQLAlchemy metadata, then runs the repository on Postgres."""
import os
from pathlib import Path

import pytest
from sqlalchemy import inspect, text

from bep.db import SCHEMA, Repository, make_engine, metadata

MIG = Path(__file__).resolve().parents[2] / "supabase" / "migrations" / "20261204000001_football_engine.sql"
URL = os.environ.get("TEST_PG_URL")


def _apply(eng):
    raw = eng.raw_connection()
    try:
        raw.driver_connection.execute(MIG.read_text())  # no params -> no placeholder parsing
        raw.commit()
    finally:
        raw.close()


@pytest.mark.skipif(not URL, reason="TEST_PG_URL not set (no Postgres available)")
def test_migration_matches_metadata_and_repo_works():
    eng = make_engine(URL)
    with eng.begin() as c:
        c.execute(text("drop schema if exists football cascade"))
    _apply(eng)
    insp = inspect(eng)
    for t in metadata.sorted_tables:
        cols_db = {c["name"] for c in insp.get_columns(t.name, schema=SCHEMA)}
        assert cols_db == {c.name for c in t.columns}, t.name
    _apply(eng)  # idempotent re-apply
    repo = Repository(eng)
    from datetime import datetime, timezone
    repo.upsert_fixture({"key": "pg:1", "league": "L", "country": "C", "home": "H", "away": "A",
                         "kickoff": datetime(2026, 12, 5, tzinfo=timezone.utc), "status": "NS", "provider": "t",
                         "provider_ids": {"t": "1"}})
    rid = repo.create_run("pg:1", "fhg", "v", "DISCOVERED", ["x"], {}, {"tags": []})
    assert repo.record_order(rid, "entry", "M", "S", "BACK", 10, None, 10, 2.0, [{"price": 2.0, "size": 10}], "MATCHED", None, None)
    assert repo.record_order(rid, "entry", "M", "S", "BACK", 10, None, 10, 2.0, [], "MATCHED", None, None) is None
    assert repo.create_alert("k", "info", "t") and repo.create_alert("k", "info", "t") is None
    with eng.begin() as c:
        rls = c.execute(text("select bool_and(rowsecurity) from pg_tables where schemaname='football'")).scalar()
    assert rls is True

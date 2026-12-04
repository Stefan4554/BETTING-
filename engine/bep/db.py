"""Database schema (SQLAlchemy Core) and repository.

Production: PostgreSQL/Supabase, schema ``football`` (created by
``supabase/migrations/20261204000001_football_engine.sql``; keep both in sync — a test
checks that the migration and this metadata agree). Tests/dev: SQLite with the schema
name translated away.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from sqlalchemy import (JSON, BigInteger, Column, DateTime, Float, ForeignKey, Integer, MetaData, String, Table,
                        Text, UniqueConstraint, create_engine, event, func, insert, select, update)
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

SCHEMA = "football"
metadata = MetaData(schema=SCHEMA)

TS = DateTime(timezone=True)
ID = BigInteger().with_variant(Integer, "sqlite")


def _now() -> datetime:
    return datetime.now(timezone.utc)


fixtures = Table(
    "fixtures", metadata,
    Column("key", String(64), primary_key=True),
    Column("league", Text, nullable=False),
    Column("country", Text, nullable=False),
    Column("home", Text, nullable=False),
    Column("away", Text, nullable=False),
    Column("kickoff", TS, nullable=False),
    Column("status", String(8), nullable=False),
    Column("provider", String(32), nullable=False),
    Column("provider_ids", JSON, nullable=False),
    Column("home_id", String(64)),
    Column("away_id", String(64)),
    Column("league_id", String(64)),
    Column("last_snapshot", JSON),
    Column("last_snapshot_at", TS),
    Column("created_at", TS, nullable=False, default=_now),
    Column("updated_at", TS, nullable=False, default=_now),
)

strategy_runs = Table(
    "strategy_runs", metadata,
    Column("id", ID, primary_key=True, autoincrement=True),
    Column("fixture_key", String(64), ForeignKey(f"{SCHEMA}.fixtures.key"), nullable=False),
    Column("strategy_id", String(32), nullable=False),
    Column("strategy_version", String(96), nullable=False),
    Column("state", String(32), nullable=False),
    Column("reasons", JSON, nullable=False),
    Column("metrics", JSON, nullable=False),
    Column("data", JSON, nullable=False),
    Column("created_at", TS, nullable=False, default=_now),
    Column("updated_at", TS, nullable=False, default=_now),
    UniqueConstraint("fixture_key", "strategy_id", name="uq_run_fixture_strategy"),
)

state_transitions = Table(
    "state_transitions", metadata,
    Column("id", ID, primary_key=True, autoincrement=True),
    Column("run_id", ID, ForeignKey(f"{SCHEMA}.strategy_runs.id"), nullable=False),
    Column("from_state", String(32)),
    Column("to_state", String(32), nullable=False),
    Column("reason", Text, nullable=False),
    Column("at", TS, nullable=False, default=_now),
)

orders = Table(
    "orders", metadata,
    Column("id", ID, primary_key=True, autoincrement=True),
    Column("run_id", ID, ForeignKey(f"{SCHEMA}.strategy_runs.id"), nullable=False),
    Column("tag", String(64), nullable=False),
    Column("market", String(32), nullable=False),
    Column("selection", String(32), nullable=False),
    Column("side", String(4), nullable=False),
    Column("requested_stake", Float, nullable=False),
    Column("limit_odds", Float),
    Column("matched_stake", Float, nullable=False),
    Column("avg_odds", Float),
    Column("fills", JSON, nullable=False),
    Column("status", String(16), nullable=False),  # MATCHED | PARTIAL | LAPSED | REJECTED
    Column("reject_reason", Text),
    Column("book", JSON),
    Column("paper", Integer, nullable=False, default=1),
    Column("created_at", TS, nullable=False, default=_now),
    UniqueConstraint("run_id", "tag", name="uq_order_run_tag"),
)

bets = Table(
    "bets", metadata,
    Column("id", ID, primary_key=True, autoincrement=True),
    Column("run_id", ID, ForeignKey(f"{SCHEMA}.strategy_runs.id"), nullable=False),
    Column("order_id", ID, ForeignKey(f"{SCHEMA}.orders.id"), nullable=False),
    Column("market", String(32), nullable=False),
    Column("selection", String(32), nullable=False),
    Column("side", String(4), nullable=False),
    Column("stake", Float, nullable=False),
    Column("odds", Float, nullable=False),
    Column("created_at", TS, nullable=False, default=_now),
)

settlements = Table(
    "settlements", metadata,
    Column("run_id", ID, ForeignKey(f"{SCHEMA}.strategy_runs.id"), primary_key=True),
    Column("final_home", Integer),
    Column("final_away", Integer),
    Column("ht_home", Integer),
    Column("ht_away", Integer),
    Column("gross", Float, nullable=False),
    Column("commission", Float, nullable=False),
    Column("net", Float, nullable=False),
    Column("stake_total", Float, nullable=False),
    Column("max_liability", Float, nullable=False),
    Column("by_market", JSON, nullable=False),
    Column("void", Integer, nullable=False, default=0),
    Column("settled_at", TS, nullable=False, default=_now),
)

alerts = Table(
    "alerts", metadata,
    Column("id", ID, primary_key=True, autoincrement=True),
    Column("dedup_key", String(200), nullable=False, unique=True),
    Column("kind", String(32), nullable=False),
    Column("fixture_key", String(64)),
    Column("run_id", ID),
    Column("text", Text, nullable=False),
    Column("created_at", TS, nullable=False, default=_now),
    Column("sent_at", TS),
    Column("send_error", Text),
)

risk_events = Table(
    "risk_events", metadata,
    Column("id", ID, primary_key=True, autoincrement=True),
    Column("kind", String(32), nullable=False),
    Column("run_id", ID),
    Column("detail", JSON, nullable=False),
    Column("at", TS, nullable=False, default=_now),
)

system_state = Table(
    "system_state", metadata,
    Column("key", String(64), primary_key=True),
    Column("value", JSON, nullable=False),
    Column("updated_at", TS, nullable=False, default=_now),
)

provider_health = Table(
    "provider_health", metadata,
    Column("provider", String(32), primary_key=True),
    Column("status", String(16), nullable=False),
    Column("last_ok_at", TS),
    Column("last_error_at", TS),
    Column("last_error", Text),
    Column("calls_day", String(10)),
    Column("calls_today", Integer, nullable=False, default=0),
    Column("latency_ms", Float),
    Column("updated_at", TS, nullable=False, default=_now),
)

provider_errors = Table(
    "provider_errors", metadata,
    Column("id", ID, primary_key=True, autoincrement=True),
    Column("provider", String(32), nullable=False),
    Column("endpoint", Text, nullable=False),
    Column("error", Text, nullable=False),
    Column("at", TS, nullable=False, default=_now),
)

snapshots = Table(
    "snapshots", metadata,
    Column("id", ID, primary_key=True, autoincrement=True),
    Column("fixture_key", String(64), nullable=False),
    Column("kind", String(16), nullable=False),  # live | book
    Column("observed_at", TS, nullable=False),
    Column("source", String(32), nullable=False),
    Column("payload", JSON, nullable=False),
)


def make_engine(url: str) -> Engine:
    if url.startswith("sqlite"):
        eng = create_engine(url, execution_options={"schema_translate_map": {SCHEMA: None}},
                            connect_args={"check_same_thread": False})

        @event.listens_for(eng, "connect")
        def _fk(dbapi_conn, _):  # pragma: no cover - trivial
            dbapi_conn.execute("PRAGMA foreign_keys=ON")
        return eng
    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://"):]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return create_engine(url, pool_pre_ping=True)


def create_all(eng: Engine) -> None:
    """Dev/test convenience. Production schema comes from the SQL migration."""
    metadata.create_all(eng)


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


class Repository:
    def __init__(self, eng: Engine):
        self.eng = eng

    # ---- fixtures ----
    def upsert_fixture(self, row: dict[str, Any]) -> None:
        row = dict(row)
        row["updated_at"] = _now()
        with self.eng.begin() as c:
            existing = c.execute(select(fixtures.c.key, fixtures.c.provider_ids).where(fixtures.c.key == row["key"])).first()
            if existing:
                merged = dict(existing.provider_ids or {})
                merged.update(row.get("provider_ids") or {})
                row["provider_ids"] = merged
                c.execute(update(fixtures).where(fixtures.c.key == row["key"]).values(**row))
            else:
                row.setdefault("created_at", _now())
                c.execute(insert(fixtures).values(**row))

    def get_fixture(self, key: str) -> dict | None:
        with self.eng.connect() as c:
            r = c.execute(select(fixtures).where(fixtures.c.key == key)).mappings().first()
            return dict(r) if r else None

    def fixtures_between(self, start: datetime, end: datetime) -> list[dict]:
        with self.eng.connect() as c:
            rows = c.execute(select(fixtures).where(fixtures.c.kickoff >= start, fixtures.c.kickoff < end)
                             .order_by(fixtures.c.kickoff)).mappings().all()
            return [dict(r) for r in rows]

    def set_fixture_snapshot(self, key: str, status: str, snap: dict, at: datetime) -> None:
        with self.eng.begin() as c:
            c.execute(update(fixtures).where(fixtures.c.key == key)
                      .values(status=status, last_snapshot=snap, last_snapshot_at=at, updated_at=_now()))

    # ---- runs ----
    def get_run(self, fixture_key: str, strategy_id: str) -> dict | None:
        with self.eng.connect() as c:
            r = c.execute(select(strategy_runs).where(strategy_runs.c.fixture_key == fixture_key,
                                                      strategy_runs.c.strategy_id == strategy_id)).mappings().first()
            return dict(r) if r else None

    def get_run_by_id(self, run_id: int) -> dict | None:
        with self.eng.connect() as c:
            r = c.execute(select(strategy_runs).where(strategy_runs.c.id == run_id)).mappings().first()
            return dict(r) if r else None

    def create_run(self, fixture_key: str, strategy_id: str, version: str, state: str, reasons: list[str],
                   metrics: dict, data: dict) -> int:
        with self.eng.begin() as c:
            res = c.execute(insert(strategy_runs).values(
                fixture_key=fixture_key, strategy_id=strategy_id, strategy_version=version, state=state,
                reasons=reasons, metrics=_jsonable(metrics), data=_jsonable(data), created_at=_now(), updated_at=_now()))
            run_id = int(res.inserted_primary_key[0])
            c.execute(insert(state_transitions).values(run_id=run_id, from_state=None, to_state=state,
                                                       reason="; ".join(reasons) or "created", at=_now()))
            return run_id

    def update_run(self, run_id: int, *, state: str | None = None, reason: str | None = None,
                   reasons: list[str] | None = None, metrics: dict | None = None, data: dict | None = None) -> None:
        with self.eng.begin() as c:
            cur = c.execute(select(strategy_runs.c.state).where(strategy_runs.c.id == run_id)).scalar_one()
            vals: dict[str, Any] = {"updated_at": _now()}
            if state is not None and state != cur:
                vals["state"] = state
                c.execute(insert(state_transitions).values(run_id=run_id, from_state=cur, to_state=state,
                                                           reason=reason or "", at=_now()))
            if reasons is not None:
                vals["reasons"] = reasons
            if metrics is not None:
                vals["metrics"] = _jsonable(metrics)
            if data is not None:
                vals["data"] = _jsonable(data)
            c.execute(update(strategy_runs).where(strategy_runs.c.id == run_id).values(**vals))

    def runs(self, states: Iterable[str] | None = None, strategy_id: str | None = None) -> list[dict]:
        q = select(strategy_runs)
        if states is not None:
            q = q.where(strategy_runs.c.state.in_(list(states)))
        if strategy_id:
            q = q.where(strategy_runs.c.strategy_id == strategy_id)
        with self.eng.connect() as c:
            return [dict(r) for r in c.execute(q.order_by(strategy_runs.c.id)).mappings().all()]

    def transitions(self, run_id: int) -> list[dict]:
        with self.eng.connect() as c:
            return [dict(r) for r in c.execute(select(state_transitions).where(state_transitions.c.run_id == run_id)
                                               .order_by(state_transitions.c.id)).mappings().all()]

    # ---- orders / bets ----
    def order_exists(self, run_id: int, tag: str) -> bool:
        with self.eng.connect() as c:
            return c.execute(select(orders.c.id).where(orders.c.run_id == run_id, orders.c.tag == tag)).first() is not None

    def record_order(self, run_id: int, tag: str, market: str, selection: str, side: str, requested: float,
                     limit_odds: float | None, matched: float, avg_odds: float | None, fills: list[dict],
                     status: str, reject_reason: str | None, book: dict | None) -> int | None:
        """Idempotent on (run_id, tag): returns None if this tag was already recorded."""
        try:
            with self.eng.begin() as c:
                res = c.execute(insert(orders).values(
                    run_id=run_id, tag=tag, market=market, selection=selection, side=side, requested_stake=requested,
                    limit_odds=limit_odds, matched_stake=matched, avg_odds=avg_odds, fills=fills, status=status,
                    reject_reason=reject_reason, book=_jsonable(book), paper=1, created_at=_now()))
                oid = int(res.inserted_primary_key[0])
                for f in fills:
                    c.execute(insert(bets).values(run_id=run_id, order_id=oid, market=market, selection=selection,
                                                  side=side, stake=f["size"], odds=f["price"], created_at=_now()))
                return oid
        except IntegrityError:
            return None

    def bets_for_run(self, run_id: int) -> list[dict]:
        with self.eng.connect() as c:
            return [dict(r) for r in c.execute(select(bets).where(bets.c.run_id == run_id).order_by(bets.c.id)).mappings().all()]

    def orders_for_run(self, run_id: int) -> list[dict]:
        with self.eng.connect() as c:
            return [dict(r) for r in c.execute(select(orders).where(orders.c.run_id == run_id).order_by(orders.c.id)).mappings().all()]

    # ---- settlements ----
    def record_settlement(self, run_id: int, **vals: Any) -> bool:
        try:
            with self.eng.begin() as c:
                c.execute(insert(settlements).values(run_id=run_id, settled_at=_now(), **_jsonable(vals)))
            return True
        except IntegrityError:
            return False

    def settlements_since(self, since: datetime | None = None) -> list[dict]:
        q = select(settlements, strategy_runs.c.strategy_id, strategy_runs.c.fixture_key,
                   strategy_runs.c.strategy_version).join(strategy_runs, strategy_runs.c.id == settlements.c.run_id)
        if since:
            q = q.where(settlements.c.settled_at >= since)
        with self.eng.connect() as c:
            rows = [dict(r) for r in c.execute(q.order_by(settlements.c.settled_at)).mappings().all()]
        for r in rows:
            r["settled_at"] = _aware(r["settled_at"])
        return rows

    # ---- alerts (dedup) ----
    def create_alert(self, dedup_key: str, kind: str, text: str, fixture_key: str | None = None,
                     run_id: int | None = None) -> int | None:
        try:
            with self.eng.begin() as c:
                res = c.execute(insert(alerts).values(dedup_key=dedup_key[:200], kind=kind, text=text,
                                                      fixture_key=fixture_key, run_id=run_id, created_at=_now()))
                return int(res.inserted_primary_key[0])
        except IntegrityError:
            return None

    def unsent_alerts(self, limit: int = 50) -> list[dict]:
        with self.eng.connect() as c:
            return [dict(r) for r in c.execute(select(alerts).where(alerts.c.sent_at.is_(None))
                                               .order_by(alerts.c.id).limit(limit)).mappings().all()]

    def mark_alert(self, alert_id: int, error: str | None = None) -> None:
        with self.eng.begin() as c:
            if error:
                c.execute(update(alerts).where(alerts.c.id == alert_id).values(send_error=error[:500]))
            else:
                c.execute(update(alerts).where(alerts.c.id == alert_id).values(sent_at=_now(), send_error=None))

    def recent_alerts(self, limit: int = 50) -> list[dict]:
        with self.eng.connect() as c:
            return [dict(r) for r in c.execute(select(alerts).order_by(alerts.c.id.desc()).limit(limit)).mappings().all()]

    # ---- risk / system ----
    def risk_event(self, kind: str, detail: dict, run_id: int | None = None) -> None:
        with self.eng.begin() as c:
            c.execute(insert(risk_events).values(kind=kind, run_id=run_id, detail=_jsonable(detail), at=_now()))

    def get_state(self, key: str, default: Any = None) -> Any:
        with self.eng.connect() as c:
            r = c.execute(select(system_state.c.value).where(system_state.c.key == key)).first()
            return r[0] if r else default

    def set_state(self, key: str, value: Any) -> None:
        with self.eng.begin() as c:
            if c.execute(select(system_state.c.key).where(system_state.c.key == key)).first():
                c.execute(update(system_state).where(system_state.c.key == key).values(value=value, updated_at=_now()))
            else:
                c.execute(insert(system_state).values(key=key, value=value, updated_at=_now()))

    # ---- providers ----
    def provider_ok(self, provider: str, latency_ms: float) -> None:
        self._provider_touch(provider, status="OK", last_ok_at=_now(), latency_ms=latency_ms)

    def provider_fail(self, provider: str, endpoint: str, error: str) -> None:
        self._provider_touch(provider, status="ERROR", last_error_at=_now(), last_error=error[:500])
        with self.eng.begin() as c:
            c.execute(insert(provider_errors).values(provider=provider, endpoint=endpoint[:500], error=error[:2000], at=_now()))

    def _provider_touch(self, provider: str, **vals: Any) -> None:
        day = _now().strftime("%Y-%m-%d")
        with self.eng.begin() as c:
            r = c.execute(select(provider_health).where(provider_health.c.provider == provider)).mappings().first()
            if r is None:
                c.execute(insert(provider_health).values(provider=provider, calls_day=day, calls_today=1,
                                                         updated_at=_now(), **vals))
            else:
                calls = (r["calls_today"] + 1) if r["calls_day"] == day else 1
                c.execute(update(provider_health).where(provider_health.c.provider == provider)
                          .values(calls_day=day, calls_today=calls, updated_at=_now(), **vals))

    def provider_status(self) -> list[dict]:
        with self.eng.connect() as c:
            return [dict(r) for r in c.execute(select(provider_health)).mappings().all()]

    # ---- snapshots (audit + replay recording) ----
    def store_snapshot(self, fixture_key: str, kind: str, observed_at: datetime, source: str, payload: dict) -> None:
        with self.eng.begin() as c:
            c.execute(insert(snapshots).values(fixture_key=fixture_key, kind=kind, observed_at=observed_at,
                                               source=source, payload=_jsonable(payload)))

    def count(self, table: Table) -> int:
        with self.eng.connect() as c:
            return int(c.execute(select(func.count()).select_from(table)).scalar_one())


def _jsonable(obj: Any) -> Any:
    return json.loads(json.dumps(obj, default=_default))


def _default(o: Any) -> Any:
    if isinstance(o, datetime):
        return o.isoformat()
    if isinstance(o, timedelta):
        return o.total_seconds()
    if hasattr(o, "value"):
        return o.value
    if hasattr(o, "__dict__"):
        return o.__dict__
    if isinstance(o, (set, tuple)):
        return list(o)
    return str(o)

-- Betting Edge Pro — football trading engine (PAPER TRADING ONLY).
-- Separate schema so it never collides with the tennis terminal tables in public.
-- Keep in sync with engine/bep/db.py (engine/tests/test_migration.py checks this).
-- Access model: the Python worker/API connect with the database owner / service role
-- (bypasses RLS). anon/authenticated get NO access; RLS is enabled with no policies.

create schema if not exists football;

create table if not exists football.alerts (
	id BIGSERIAL NOT NULL, 
	dedup_key VARCHAR(200) NOT NULL, 
	kind VARCHAR(32) NOT NULL, 
	fixture_key VARCHAR(64), 
	run_id BIGINT, 
	text TEXT NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	sent_at TIMESTAMP WITH TIME ZONE, 
	send_error TEXT, 
	PRIMARY KEY (id), 
	UNIQUE (dedup_key)
);

create table if not exists football.fixtures (
	key VARCHAR(64) NOT NULL, 
	league TEXT NOT NULL, 
	country TEXT NOT NULL, 
	home TEXT NOT NULL, 
	away TEXT NOT NULL, 
	kickoff TIMESTAMP WITH TIME ZONE NOT NULL, 
	status VARCHAR(8) NOT NULL, 
	provider VARCHAR(32) NOT NULL, 
	provider_ids JSON NOT NULL, 
	home_id VARCHAR(64), 
	away_id VARCHAR(64), 
	league_id VARCHAR(64), 
	last_snapshot JSON, 
	last_snapshot_at TIMESTAMP WITH TIME ZONE, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (key)
);

create table if not exists football.provider_errors (
	id BIGSERIAL NOT NULL, 
	provider VARCHAR(32) NOT NULL, 
	endpoint TEXT NOT NULL, 
	error TEXT NOT NULL, 
	at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id)
);

create table if not exists football.provider_health (
	provider VARCHAR(32) NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	last_ok_at TIMESTAMP WITH TIME ZONE, 
	last_error_at TIMESTAMP WITH TIME ZONE, 
	last_error TEXT, 
	calls_day VARCHAR(10), 
	calls_today INTEGER NOT NULL, 
	latency_ms FLOAT, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (provider)
);

create table if not exists football.risk_events (
	id BIGSERIAL NOT NULL, 
	kind VARCHAR(32) NOT NULL, 
	run_id BIGINT, 
	detail JSON NOT NULL, 
	at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id)
);

create table if not exists football.snapshots (
	id BIGSERIAL NOT NULL, 
	fixture_key VARCHAR(64) NOT NULL, 
	kind VARCHAR(16) NOT NULL, 
	observed_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	source VARCHAR(32) NOT NULL, 
	payload JSON NOT NULL, 
	PRIMARY KEY (id)
);

create table if not exists football.system_state (
	key VARCHAR(64) NOT NULL, 
	value JSON NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (key)
);

create table if not exists football.strategy_runs (
	id BIGSERIAL NOT NULL, 
	fixture_key VARCHAR(64) NOT NULL, 
	strategy_id VARCHAR(32) NOT NULL, 
	strategy_version VARCHAR(96) NOT NULL, 
	state VARCHAR(32) NOT NULL, 
	reasons JSON NOT NULL, 
	metrics JSON NOT NULL, 
	data JSON NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_run_fixture_strategy UNIQUE (fixture_key, strategy_id), 
	FOREIGN KEY(fixture_key) REFERENCES football.fixtures (key)
);

create table if not exists football.orders (
	id BIGSERIAL NOT NULL, 
	run_id BIGINT NOT NULL, 
	tag VARCHAR(64) NOT NULL, 
	market VARCHAR(32) NOT NULL, 
	selection VARCHAR(32) NOT NULL, 
	side VARCHAR(4) NOT NULL, 
	requested_stake FLOAT NOT NULL, 
	limit_odds FLOAT, 
	matched_stake FLOAT NOT NULL, 
	avg_odds FLOAT, 
	fills JSON NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	reject_reason TEXT, 
	book JSON, 
	paper INTEGER NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_order_run_tag UNIQUE (run_id, tag), 
	FOREIGN KEY(run_id) REFERENCES football.strategy_runs (id)
);

create table if not exists football.settlements (
	run_id BIGINT NOT NULL, 
	final_home INTEGER, 
	final_away INTEGER, 
	ht_home INTEGER, 
	ht_away INTEGER, 
	gross FLOAT NOT NULL, 
	commission FLOAT NOT NULL, 
	net FLOAT NOT NULL, 
	stake_total FLOAT NOT NULL, 
	max_liability FLOAT NOT NULL, 
	by_market JSON NOT NULL, 
	void INTEGER NOT NULL, 
	settled_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (run_id), 
	FOREIGN KEY(run_id) REFERENCES football.strategy_runs (id)
);

create table if not exists football.state_transitions (
	id BIGSERIAL NOT NULL, 
	run_id BIGINT NOT NULL, 
	from_state VARCHAR(32), 
	to_state VARCHAR(32) NOT NULL, 
	reason TEXT NOT NULL, 
	at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(run_id) REFERENCES football.strategy_runs (id)
);

create table if not exists football.bets (
	id BIGSERIAL NOT NULL, 
	run_id BIGINT NOT NULL, 
	order_id BIGINT NOT NULL, 
	market VARCHAR(32) NOT NULL, 
	selection VARCHAR(32) NOT NULL, 
	side VARCHAR(4) NOT NULL, 
	stake FLOAT NOT NULL, 
	odds FLOAT NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(run_id) REFERENCES football.strategy_runs (id), 
	FOREIGN KEY(order_id) REFERENCES football.orders (id)
);


create index if not exists ix_runs_state on football.strategy_runs (state);
create index if not exists ix_runs_fixture on football.strategy_runs (fixture_key);
create index if not exists ix_transitions_run on football.state_transitions (run_id);
create index if not exists ix_orders_run on football.orders (run_id);
create index if not exists ix_bets_run on football.bets (run_id);
create index if not exists ix_settlements_at on football.settlements (settled_at);
create index if not exists ix_alerts_unsent on football.alerts (id) where sent_at is null;
create index if not exists ix_fixtures_kickoff on football.fixtures (kickoff);
create index if not exists ix_snapshots_fixture on football.snapshots (fixture_key, observed_at);

do $$
declare t text;
begin
  for t in select tablename from pg_tables where schemaname = 'football' loop
    execute format('alter table football.%I enable row level security', t);
    execute format('revoke all on football.%I from public', t);
    if exists (select 1 from pg_roles where rolname = 'anon') then
      execute format('revoke all on football.%I from anon', t);
    end if;
    if exists (select 1 from pg_roles where rolname = 'authenticated') then
      execute format('revoke all on football.%I from authenticated', t);
    end if;
  end loop;
end $$;

revoke all on schema football from public;

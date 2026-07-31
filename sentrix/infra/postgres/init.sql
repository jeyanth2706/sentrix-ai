-- SentriX AI — database bootstrap.
-- Extensions and TimescaleDB hypertables. Schema itself is owned by Alembic.

CREATE EXTENSION IF NOT EXISTS "pgcrypto";
CREATE EXTENSION IF NOT EXISTS "pg_trgm";
CREATE EXTENSION IF NOT EXISTS "btree_gin";
CREATE EXTENSION IF NOT EXISTS "citext";
CREATE EXTENSION IF NOT EXISTS "timescaledb";

-- Applied post-migration by scripts/init-timescale.sh:
--   SELECT create_hypertable('events','occurred_at', chunk_time_interval => INTERVAL '1 day');
--   SELECT create_hypertable('tracks','t_start',     chunk_time_interval => INTERVAL '1 day');
--   SELECT create_hypertable('device_telemetry','ts',chunk_time_interval => INTERVAL '1 day');
--   SELECT create_hypertable('audit_log','ts',       chunk_time_interval => INTERVAL '7 days');

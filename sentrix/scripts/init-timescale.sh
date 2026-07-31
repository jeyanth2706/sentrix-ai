#!/usr/bin/env bash
# Convert high-volume tables into TimescaleDB hypertables after migration.
# Idempotent: safe to re-run.
set -euo pipefail

PGURL="${DATABASE_URL_SYNC:-postgresql://sentrix:sentrix@localhost:5432/sentrix}"

echo "==> Converting hot tables to hypertables"
psql "$PGURL" <<'SQL'
SELECT create_hypertable('events','occurred_at',
       chunk_time_interval => INTERVAL '1 day', if_not_exists => TRUE, migrate_data => TRUE);
SELECT create_hypertable('tracks','t_start',
       chunk_time_interval => INTERVAL '1 day', if_not_exists => TRUE, migrate_data => TRUE);
SELECT create_hypertable('device_telemetry','ts',
       chunk_time_interval => INTERVAL '1 day', if_not_exists => TRUE, migrate_data => TRUE);
SELECT create_hypertable('audit_log','ts',
       chunk_time_interval => INTERVAL '7 days', if_not_exists => TRUE, migrate_data => TRUE);

-- Compression. Event and telemetry rows are written once and read by range.
ALTER TABLE events SET (timescaledb.compress,
  timescaledb.compress_segmentby = 'org_id, channel_id',
  timescaledb.compress_orderby   = 'occurred_at DESC');
ALTER TABLE device_telemetry SET (timescaledb.compress,
  timescaledb.compress_segmentby = 'device_id',
  timescaledb.compress_orderby   = 'ts DESC');

SELECT add_compression_policy('events',           INTERVAL '7 days', if_not_exists => TRUE);
SELECT add_compression_policy('device_telemetry', INTERVAL '3 days', if_not_exists => TRUE);

-- Retention. Deliberately conservative defaults; per-tenant policy is
-- enforced separately by the compliance worker, which also writes a
-- verifiable deletion record.
SELECT add_retention_policy('events',           INTERVAL '365 days', if_not_exists => TRUE);
SELECT add_retention_policy('tracks',           INTERVAL '180 days', if_not_exists => TRUE);
SELECT add_retention_policy('device_telemetry', INTERVAL '395 days', if_not_exists => TRUE);

-- Hourly rollup so dashboards never scan raw telemetry.
CREATE MATERIALIZED VIEW IF NOT EXISTS device_health_hourly
WITH (timescaledb.continuous) AS
SELECT time_bucket('1 hour', ts) AS bucket,
       org_id, site_id, device_id,
       avg(CASE WHEN reachable THEN 1.0 ELSE 0.0 END) AS availability,
       avg(rtt_ms)          AS avg_rtt,
       max(packet_loss_pct) AS max_loss,
       avg(stream_fps)      AS avg_fps,
       avg(blur_score)      AS avg_blur,
       max(disk_used_pct)   AS disk_used
FROM device_telemetry
GROUP BY bucket, org_id, site_id, device_id
WITH NO DATA;

SELECT add_continuous_aggregate_policy('device_health_hourly',
  start_offset => INTERVAL '3 days', end_offset => INTERVAL '1 hour',
  schedule_interval => INTERVAL '30 minutes', if_not_exists => TRUE);
SQL
echo "==> Hypertables ready"

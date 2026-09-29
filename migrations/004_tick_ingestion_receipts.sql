-- Receipts survive top-trade pruning and process restarts. Keep identity only;
-- full tick payloads remain bounded by the per-instrument retention policy.
CREATE TABLE tick_ingestion_receipts (
    asset_type TEXT NOT NULL,
    instrument TEXT NOT NULL,
    identity TEXT NOT NULL,
    PRIMARY KEY(asset_type, instrument, identity)
) WITHOUT ROWID;

INSERT INTO tick_ingestion_receipts(asset_type, instrument, identity)
SELECT asset_type, instrument, identity FROM watched_ticks;

CREATE TABLE tick_ingestion_state (
    asset_type TEXT NOT NULL,
    instrument TEXT NOT NULL,
    processed_at TEXT NOT NULL,
    PRIMARY KEY(asset_type, instrument)
) WITHOUT ROWID;

INSERT INTO tick_ingestion_state(asset_type, instrument, processed_at)
SELECT asset_type, instrument, CURRENT_TIMESTAMP FROM watched_ticks
GROUP BY asset_type, instrument;

INSERT OR IGNORE INTO tick_ingestion_state(asset_type, instrument, processed_at)
SELECT asset_type, instrument, CURRENT_TIMESTAMP FROM monitor_coverage
WHERE json_extract(value_json, '$.state') = 'available_window';

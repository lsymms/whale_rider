CREATE TABLE watched_ticks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_type TEXT NOT NULL,
    instrument TEXT NOT NULL,
    underlying TEXT NOT NULL,
    identity TEXT NOT NULL,
    event_time TEXT,
    notional REAL,
    record_json TEXT NOT NULL,
    UNIQUE(asset_type, instrument, identity)
);
CREATE INDEX watched_ticks_rank ON watched_ticks(asset_type, instrument, notional DESC, event_time DESC);
CREATE INDEX watched_ticks_underlying ON watched_ticks(underlying, notional DESC);
CREATE INDEX watched_ticks_global_rank ON watched_ticks(notional DESC, event_time DESC, id DESC);
CREATE TABLE monitor_coverage (
    asset_type TEXT NOT NULL,
    instrument TEXT NOT NULL,
    value_json TEXT NOT NULL,
    PRIMARY KEY(asset_type, instrument)
);

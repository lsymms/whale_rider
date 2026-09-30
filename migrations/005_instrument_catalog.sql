CREATE TABLE instrument_catalog (
    symbol TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    sub_category TEXT NOT NULL,
    status TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX instrument_catalog_symbol_idx ON instrument_catalog(symbol);
CREATE INDEX instrument_catalog_name_idx ON instrument_catalog(name);

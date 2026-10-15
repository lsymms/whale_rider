CREATE TABLE option_contract_catalog (
    instrument TEXT PRIMARY KEY,
    underlying TEXT NOT NULL,
    expiry TEXT,
    right TEXT,
    strike TEXT,
    metadata_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    new_on_date TEXT
);
CREATE INDEX option_contract_catalog_underlying ON option_contract_catalog(underlying, expiry, right, strike);
CREATE INDEX option_contract_catalog_new_on_date ON option_contract_catalog(new_on_date);

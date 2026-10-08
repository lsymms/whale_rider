CREATE TABLE option_open_interest (
    instrument TEXT NOT NULL,
    underlying TEXT NOT NULL,
    sample_date TEXT NOT NULL,
    open_interest INTEGER NOT NULL,
    quote_time TEXT,
    received_at TEXT NOT NULL,
    PRIMARY KEY(instrument, sample_date)
);
CREATE INDEX option_open_interest_underlying_date ON option_open_interest(underlying, sample_date DESC);

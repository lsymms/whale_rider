"""Durable watch preferences and bounded per-instrument trade retention."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
import csv
import io
import hashlib
import json
import re

from backend.adapters.webull.market import normalize_webull_tick
from backend.domain.market import SourceMode
from backend.storage.trade_query import TradeQuery


def validate_settings(value):
    if not isinstance(value, dict) or set(value) - {"stock_symbols", "option_contracts", "option_chains"}:
        raise ValueError("settings must contain stock_symbols, option_contracts, and option_chains")
    def symbols(items):
        if not isinstance(items, list) or not all(isinstance(s, str) and re.fullmatch(r"[A-Za-z][A-Za-z.\- ]{0,11}", s.strip()) for s in items):
            raise ValueError("tickers must use letters, dots, hyphens, or spaces")
        return list(dict.fromkeys(s.strip().upper() for s in items))
    stocks = symbols(value.get("stock_symbols", []))
    chains = symbols(value.get("option_chains", []))
    contracts = value.get("option_contracts", [])
    if not isinstance(contracts, list):
        raise ValueError("option_contracts must be a list")
    result = {}
    for item in contracts:
        if not isinstance(item, dict) or not isinstance(item.get("instrument_id"), str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", item["instrument_id"]):
            raise ValueError("invalid option contract")
        underlying = symbols([item.get("underlying")])[0]
        identifier = item["instrument_id"].upper()
        if identifier in result and result[identifier]["underlying"] != underlying:
            raise ValueError("conflicting option underlying")
        result[identifier] = {"instrument_id": identifier, "underlying": underlying}
    return {"stock_symbols": stocks, "option_contracts": list(result.values()), "option_chains": chains}


class MonitorStore:
    def __init__(self, database, retention=10_000):
        self.database, self.retention = database, retention

    def settings(self):
        with closing(self.database.connect()) as db:
            row = db.execute("SELECT value_json FROM settings WHERE key='watch_settings'").fetchone()
        return json.loads(row[0]) if row else validate_settings({})

    def save_settings(self, value):
        value = validate_settings(value)
        with closing(self.database.connect()) as db, db:
            db.execute("INSERT INTO settings(key,value_json) VALUES('watch_settings',?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=CURRENT_TIMESTAMP", (json.dumps(value),))
        return value

    def notification_settings(self, default=True):
        with closing(self.database.connect()) as db:
            row = db.execute("SELECT value_json FROM settings WHERE key='notification_settings'").fetchone()
        if row is None:
            return {"enabled": bool(default), "oi_top_movers": 5}
        value = json.loads(row[0])
        return {"enabled": bool(value.get("enabled", default)), "oi_top_movers": int(value.get("oi_top_movers", 5))}

    def save_notification_settings(self, enabled, oi_top_movers=5):
        value = {"enabled": bool(enabled), "oi_top_movers": int(oi_top_movers)}
        with closing(self.database.connect()) as db, db:
            db.execute("INSERT INTO settings(key,value_json) VALUES('notification_settings',?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=CURRENT_TIMESTAMP", (json.dumps(value),))
        return value

    def coverage(self):
        with closing(self.database.connect()) as db:
            return [json.loads(row[0]) for row in db.execute("SELECT value_json FROM monitor_coverage")]

    def record_coverage(self, asset, instrument, value):
        value = {**value, "asset_type": asset, "instrument": instrument}
        with closing(self.database.connect()) as db, db:
            db.execute("INSERT INTO monitor_coverage VALUES(?,?,?) ON CONFLICT(asset_type,instrument) DO UPDATE SET value_json=excluded.value_json", (asset, instrument, json.dumps(value)))

    def option_polling_coverage(self, instruments):
        """Load restart checkpoints without scanning or decoding stored trades."""
        identifiers = set(instruments)
        if not identifiers:
            return {}
        with closing(self.database.connect()) as db:
            return {row["instrument"]: json.loads(row["value_json"]) for row in db.execute(
                "SELECT instrument,value_json FROM monitor_coverage WHERE asset_type='option'"
            ) if row["instrument"] in identifiers}

    def option_polling_state(self, instruments):
        """Return persisted activity, refresh, and underlying-price inputs for polling priority."""
        identifiers = list(dict.fromkeys(instruments))
        if not identifiers:
            return {"activity": {}, "refreshed": {}, "underlying_prices": {}}
        with closing(self.database.connect()) as db:
            db.execute("CREATE TEMP TABLE polling_scope(instrument TEXT PRIMARY KEY)")
            db.executemany("INSERT INTO polling_scope VALUES(?)", [(value,) for value in identifiers])
            activity = {
                row["instrument"]: {"count": row["trade_count"], "latest": row["latest"]}
                for row in db.execute(
                    "SELECT instrument,COUNT(*) trade_count,MAX(event_time) latest FROM watched_ticks "
                    "WHERE asset_type='option' AND datetime(event_time) >= datetime('now','-30 days') "
                    "AND instrument IN (SELECT instrument FROM polling_scope) GROUP BY instrument"
                )
            }
            refreshed = {}
            for row in db.execute(
                "SELECT instrument,value_json FROM monitor_coverage WHERE asset_type='option' "
                "AND instrument IN (SELECT instrument FROM polling_scope)"
            ):
                value = json.loads(row["value_json"])
                if value.get("last_attempt_at"):
                    refreshed[row["instrument"]] = value["last_attempt_at"]
            underlying_prices = {}
            for row in db.execute(
                "SELECT underlying,record_json FROM (SELECT underlying,record_json,"
                "ROW_NUMBER() OVER (PARTITION BY underlying ORDER BY datetime(event_time) DESC,id DESC) position "
                "FROM watched_ticks WHERE asset_type='stock') WHERE position=1"
            ):
                value = json.loads(row["record_json"])
                if value.get("price") is not None:
                    underlying_prices[row["underlying"]] = value["price"]
        return {"activity": activity, "refreshed": refreshed, "underlying_prices": underlying_prices}

    def save_open_interest(self, contracts, snapshots, sample_date, received_at):
        underlying = {item["instrument_id"]: item["underlying"] for item in contracts}
        saved = 0
        with closing(self.database.connect()) as db, db:
            for item in snapshots:
                if not isinstance(item, dict):
                    continue
                instrument = str(item.get("symbol", "")).strip().upper()
                try:
                    value = int(item["open_interest"])
                except (KeyError, TypeError, ValueError):
                    continue
                if instrument not in underlying or value < 0:
                    continue
                quote_time = item.get("quote_time")
                db.execute(
                    "INSERT INTO option_open_interest VALUES(?,?,?,?,?,?) ON CONFLICT(instrument,sample_date) DO UPDATE SET "
                    "open_interest=excluded.open_interest,quote_time=excluded.quote_time,received_at=excluded.received_at",
                    (instrument, underlying[instrument], sample_date, value, str(quote_time) if quote_time is not None else None, received_at),
                )
                saved += 1
        return saved

    def open_interest_missing(self, instruments, sample_date):
        identifiers = list(dict.fromkeys(instruments))
        if not identifiers:
            return []
        with closing(self.database.connect()) as db:
            rows = db.execute("SELECT instrument FROM option_open_interest WHERE sample_date=?", (sample_date,)).fetchall()
        present = {row[0] for row in rows}
        return [value for value in identifiers if value not in present]

    def open_interest_options(self, instruments):
        identifiers = list(dict.fromkeys(instruments))
        if not identifiers:
            return []
        with closing(self.database.connect()) as db:
            rows = db.execute("SELECT DISTINCT instrument FROM option_open_interest").fetchall()
        with_history = {row[0] for row in rows}
        return sorted(identifiers, key=lambda value: (value not in with_history, value))

    def open_interest_catalog(self, contracts):
        """Describe tracked contracts and their change between the latest two samples."""
        tracked = {item["instrument_id"]: item for item in contracts}
        history = {}
        with closing(self.database.connect()) as db:
            rows = db.execute(
                "SELECT instrument,sample_date,open_interest FROM option_open_interest "
                "ORDER BY instrument,sample_date DESC"
            ).fetchall()
        for row in rows:
            if row["instrument"] in tracked and len(history.setdefault(row["instrument"], [])) < 2:
                history[row["instrument"]].append(row)
        result = []
        for instrument, contract in tracked.items():
            samples = history.get(instrument, [])
            latest = samples[0]["open_interest"] if samples else None
            previous = samples[1]["open_interest"] if len(samples) > 1 else None
            expiry, right, strike = contract.get("expiry"), contract.get("right"), contract.get("strike")
            encoded = re.fullmatch(r".+?(\d{6})([CP])(\d{8})", instrument)
            if encoded:
                raw_expiry, raw_right, raw_strike = encoded.groups()
                expiry = expiry or f"20{raw_expiry[:2]}-{raw_expiry[2:4]}-{raw_expiry[4:]}"
                right = right or ("CALL" if raw_right == "C" else "PUT")
                strike = strike or format(int(raw_strike) / 1000, "g")
            result.append({
                "instrument": instrument,
                "underlying": contract.get("underlying"),
                "expiry": expiry,
                "right": right,
                "strike": strike,
                "latest_open_interest": latest,
                "open_interest_change": latest - previous if previous is not None else None,
                "latest_sample_date": samples[0]["sample_date"] if samples else None,
            })
        return result

    def open_interest_history(self, instrument):
        with closing(self.database.connect()) as db:
            rows = db.execute(
                "SELECT instrument,underlying,sample_date,open_interest,quote_time,received_at FROM option_open_interest "
                "WHERE instrument=? ORDER BY sample_date", (instrument,)
            ).fetchall()
        return [dict(row) for row in rows]

    def record_option_contracts(self, contracts, discovered_at=None, discovery_date=None):
        """Persist chain membership and mark inserts after an underlying's baseline as new."""
        discovered_at = discovered_at or datetime.now(UTC).isoformat()
        discovery_date = discovery_date or discovered_at[:10]
        grouped = {}
        for item in contracts:
            instrument = str(item.get("instrument_id", "")).strip().upper()
            underlying = str(item.get("underlying", "")).strip().upper()
            if instrument and underlying:
                grouped.setdefault(underlying, []).append((instrument, item))
        inserted = []
        with closing(self.database.connect()) as db, db:
            for underlying, items in grouped.items():
                has_baseline = db.execute(
                    "SELECT 1 FROM option_contract_catalog WHERE underlying=? LIMIT 1", (underlying,)
                ).fetchone() is not None
                for instrument, item in items:
                    existing = db.execute(
                        "SELECT 1 FROM option_contract_catalog WHERE instrument=?", (instrument,)
                    ).fetchone()
                    if existing is None:
                        db.execute(
                            "INSERT INTO option_contract_catalog VALUES(?,?,?,?,?,?,?,?,?)",
                            (instrument, underlying, item.get("expiry"), item.get("right"), item.get("strike"),
                             json.dumps(item.get("metadata", {}), default=str), discovered_at, discovered_at,
                             discovery_date if has_baseline else None),
                        )
                        inserted.append(instrument)
                    else:
                        db.execute(
                            "UPDATE option_contract_catalog SET underlying=?,expiry=?,right=?,strike=?,metadata_json=?,last_seen_at=? WHERE instrument=?",
                            (underlying, item.get("expiry"), item.get("right"), item.get("strike"),
                             json.dumps(item.get("metadata", {}), default=str), discovered_at, instrument),
                        )
        return inserted

    def new_option_contracts(self, sample_date, instruments=()):
        identifiers = list(dict.fromkeys(instruments))
        with closing(self.database.connect()) as db:
            if identifiers:
                db.execute("CREATE TEMP TABLE new_contract_scope(instrument TEXT PRIMARY KEY)")
                db.executemany("INSERT INTO new_contract_scope VALUES(?)", [(value,) for value in identifiers])
                rows = db.execute(
                    "SELECT instrument,underlying,expiry,right,strike FROM option_contract_catalog "
                    "WHERE new_on_date=? AND instrument IN (SELECT instrument FROM new_contract_scope) "
                    "ORDER BY underlying,expiry,right,CAST(strike AS REAL)", (sample_date,),
                ).fetchall()
            else:
                rows = []
        return [dict(row) for row in rows]

    def has_ingestion_history(self, asset, instrument):
        with closing(self.database.connect()) as db:
            return db.execute("SELECT 1 FROM tick_ingestion_state WHERE asset_type=? AND instrument=?", (asset, instrument)).fetchone() is not None

    def enrich_contracts(self, contracts):
        """Resolve saved option ticks even after they leave the provider's window."""
        inventory = {item["instrument_id"]: item for item in contracts}
        with closing(self.database.connect()) as db:
            instruments = [row[0] for row in db.execute("SELECT DISTINCT instrument FROM watched_ticks WHERE asset_type='option'")]
        for instrument in instruments:
            item = inventory.get(instrument)
            if not item or not item.get("metadata"):
                continue
            with closing(self.database.connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                rows = db.execute("SELECT id,record_json FROM watched_ticks WHERE asset_type='option' AND instrument=?", (instrument,)).fetchall()
                for row in rows:
                    previous = json.loads(row["record_json"])
                    if previous["contract_metadata"] == item["metadata"]:
                        continue
                    tick = previous["raw"]
                    record = self._tick_record("option", instrument, item["underlying"], tick, tick.get("execution_id", tick.get("id")), item["metadata"], previous["feed_metadata"], previous["source_mode"], datetime.now(UTC))
                    record["received_at"] = previous["received_at"]
                    # Address the retained row itself. Recomputing occurrence
                    # identities from a pruned batch can target the wrong print.
                    db.execute("UPDATE watched_ticks SET notional=?,record_json=? WHERE id=?", (float(record["notional"]) if record["notional"] else None, json.dumps(record, default=str), row["id"]))

    def ingest(self, asset, instrument, underlying, ticks, *, metadata=None, feed_metadata=None, source="polled", on_append=None):
        now = datetime.now(UTC)
        occurrences = Counter()
        candidates = []
        for tick in ticks:
            raw = json.dumps(tick, sort_keys=True, default=str, separators=(",", ":"))
            digest = hashlib.sha256(raw.encode()).hexdigest()
            occurrences[digest] += 1
            provider_id = tick.get("execution_id", tick.get("id"))
            # Preserve same-shaped prints within one provider batch. Across polls,
            # absent provider IDs this is explicitly a best-effort observation key.
            identity = f"id:{provider_id}" if provider_id is not None else f"hash:{digest}:{occurrences[digest]}"
            candidates.append((identity, tick, provider_id))
        added = 0
        appended_events = []
        with closing(self.database.connect()) as db, db:
            # Serialize receipt claims, payload writes, pruning, and the history
            # checkpoint. A failure rolls all of them back, making retries safe.
            db.execute("BEGIN IMMEDIATE")
            for identity, tick, provider_id in candidates:
                fresh = db.execute("INSERT OR IGNORE INTO tick_ingestion_receipts VALUES(?,?,?)", (asset, instrument, identity)).rowcount == 1
                previous = None
                if not fresh:
                    if not metadata:
                        continue
                    row = db.execute("SELECT record_json FROM watched_ticks WHERE asset_type=? AND instrument=? AND identity=?", (asset, instrument, identity)).fetchone()
                    if row is None:
                        continue  # A retained receipt must not resurrect a pruned tick.
                    previous = json.loads(row[0])
                    if previous["contract_metadata"] == metadata:
                        continue
                record = self._tick_record(asset, instrument, underlying, tick, provider_id, metadata, feed_metadata, source, now)
                notional = float(record["notional"]) if record["notional"] else None
                if fresh:
                    db.execute("INSERT INTO watched_ticks(asset_type,instrument,underlying,identity,event_time,notional,record_json) VALUES(?,?,?,?,?,?,?)", (asset, instrument, underlying, identity, record["observed_at"], notional, json.dumps(record, default=str)))
                    added += 1
                    event = self._normalized_event(asset, instrument, underlying, tick, provider_id, metadata, source, now, receipt_identity=identity)
                    if event is not None:
                        appended_events.append(event)
                else:
                    # Metadata enrichment updates a retained observation in place;
                    # it is not ingestion and must not increment appended counts.
                    for key in ("received_at", "feed_metadata", "source_mode"):
                        record[key] = previous[key]
                    db.execute("UPDATE watched_ticks SET notional=?,record_json=? WHERE asset_type=? AND instrument=? AND identity=?", (notional, json.dumps(record, default=str), asset, instrument, identity))
            db.execute("DELETE FROM watched_ticks WHERE asset_type=? AND instrument=? AND id NOT IN (SELECT id FROM watched_ticks WHERE asset_type=? AND instrument=? ORDER BY notional DESC,event_time DESC,id DESC LIMIT ?)", (asset,instrument,asset,instrument,self.retention))
            db.execute("INSERT INTO tick_ingestion_state VALUES(?,?,?) ON CONFLICT(asset_type,instrument) DO UPDATE SET processed_at=excluded.processed_at", (asset, instrument, now.isoformat()))
        if on_append is not None:
            for event in appended_events:
                on_append(event)
        return added

    @staticmethod
    def _normalized_event(asset, instrument, underlying, tick, provider_id, metadata, source, now, receipt_identity=None):
        enriched = dict(tick)
        multiplier = (metadata or {}).get("multiplier")
        if multiplier is not None:
            enriched.setdefault("multiplier", multiplier)
        try:
            event = normalize_webull_tick(enriched, asset_type=asset, received_at=now,
                                          source_mode=SourceMode.POLLED, instrument_id=instrument,
                                          underlying=underlying)
            if receipt_identity is not None:
                receipt_id = f"receipt:{asset}:{instrument}:{receipt_identity}"
                event = replace(event, provenance=replace(event.provenance, provider_event_id=receipt_id, identity_reliable=True))
            return event
        except (ValueError, TypeError, OverflowError, OSError):
            return None

    @staticmethod
    def _tick_record(asset, instrument, underlying, tick, provider_id, metadata, feed_metadata, source, now):
        record = {"ticker": underlying, "instrument": instrument, "asset_type": asset,
                  "raw": tick, "contract_metadata": metadata or {}, "feed_metadata": feed_metadata or {}, "received_at": now.isoformat(),
                  "identity_reliable": provider_id is not None, "source_mode": source,
                  "quantity": None, "price": None,
                  "notional": None, "observed_at": None}
        try:
            event = MonitorStore._normalized_event(asset, instrument, underlying, tick, provider_id, metadata, source, now)
            if event is None:
                raise ValueError("unrecognized trade fields")
            record.update(quantity=str(event.quantity), price=str(event.price),
                          notional=str(event.notional) if event.notional is not None else None,
                          observed_at=event.event_time.isoformat(),
                          price_multiplier=str(event.price_multiplier) if event.price_multiplier else None)
        except (ValueError, TypeError, OverflowError, OSError):
            record["normalization_error"] = "unrecognized_trade_fields"
        return record

    @staticmethod
    def _watched_tickers(settings, query):
        watched = list(dict.fromkeys(settings["stock_symbols"] + settings["option_chains"] + [c["underlying"] for c in settings["option_contracts"]]))
        if query.ticker is not None and query.ticker not in watched:
            raise ValueError("ticker must be watched")
        return watched

    @staticmethod
    def _trade_sql(db, settings, resolved_options, query):
        stocks = set(settings["stock_symbols"])
        contracts = {c["instrument_id"] for c in resolved_options} | {c["instrument_id"] for c in settings["option_contracts"]}
        # Temporary scope tables avoid SQLite's bind-parameter limit for chains.
        db.execute("CREATE TEMP TABLE scope(asset TEXT, instrument TEXT, PRIMARY KEY(asset,instrument))")
        db.executemany("INSERT OR IGNORE INTO scope VALUES(?,?)", [("stock", s) for s in stocks] + [("option", s) for s in contracts])
        db.execute("CREATE TEMP TABLE chains(symbol TEXT PRIMARY KEY)")
        db.executemany("INSERT INTO chains VALUES(?)", [(s,) for s in settings["option_chains"]])
        where = "t.notional IS NOT NULL AND (EXISTS(SELECT 1 FROM scope s WHERE s.asset=t.asset_type AND s.instrument=t.instrument) OR (t.asset_type='option' AND t.underlying IN (SELECT symbol FROM chains)))"
        clauses, values, order = query.sql()
        if clauses:
            where += " AND " + " AND ".join(clauses)
        return where, values, order

    def biggest(self, settings, resolved_options, ticker=None, asset_type=None, limit=20, *, query=None):
        query = query or TradeQuery(ticker=ticker, asset_type=asset_type, page_size=limit)
        watched = self._watched_tickers(settings, query)
        with closing(self.database.connect()) as db:
            # Count and page use the same read snapshot while ingestion continues.
            db.execute("BEGIN")
            where, values, order = self._trade_sql(db, settings, resolved_options, query)
            total = db.execute(f"SELECT COUNT(*) FROM watched_ticks t WHERE {where}", values).fetchone()[0]
            rows = db.execute(f"SELECT t.id,t.record_json FROM watched_ticks t WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?", [*values, query.page_size, (query.page - 1) * query.page_size]).fetchall()
        trades = [{**json.loads(row["record_json"]), "id": str(row["id"])} for row in rows]
        return {"watched_tickers": watched, "ticker": query.ticker, "asset_type": query.asset_type, "trades": trades,
                "page": query.page, "page_size": query.page_size, "total": total,
                "total_pages": (total + query.page_size - 1) // query.page_size}

    def trades_csv(self, settings, resolved_options, query):
        self._watched_tickers(settings, query)  # Validate before starting the response.
        def generate():
            with closing(self.database.connect()) as db:
                db.execute("BEGIN")
                where, values, order = self._trade_sql(db, settings, resolved_options, query)
                rows = db.execute(f"SELECT t.id,t.record_json FROM watched_ticks t WHERE {where} ORDER BY {order}", values)
                buffer = io.StringIO(newline="")
                writer = csv.writer(buffer)
                writer.writerow(["id", "ticker", "instrument", "asset_type", "size", "size_unit", "price", "notional_usd", "observed_at_utc", "received_at_utc", "price_multiplier", "source_mode", "identity_reliable", "tick_metadata", "contract_metadata", "feed_metadata"])
                yield buffer.getvalue()
                buffer.seek(0); buffer.truncate(0)
                for row in rows:
                    item = json.loads(row["record_json"])
                    values = [row["id"], item["ticker"], item["instrument"], item["asset_type"], item["quantity"], "shares" if item["asset_type"] == "stock" else "contracts", item["price"], item["notional"], item["observed_at"], item["received_at"], item.get("price_multiplier"), item["source_mode"], item["identity_reliable"], json.dumps(item["raw"]), json.dumps(item["contract_metadata"]), json.dumps(item["feed_metadata"])]
                    # Prevent a text cell from becoming a spreadsheet formula.
                    writer.writerow(["'" + value if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r", "\n")) else value for value in values])
                    if buffer.tell() >= 65536:
                        yield buffer.getvalue()
                        buffer.seek(0); buffer.truncate(0)
                if buffer.tell():
                    yield buffer.getvalue()
        return generate()

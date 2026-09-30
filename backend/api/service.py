"""Local API facade with durable watch settings and backend market monitoring."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
import re
import time
from uuid import uuid4

from backend.domain.positions import ImportRow, ImportSource, Position, PositionSnapshot, VersionConflict, reconcile_import
from backend.domain.risk import calculate_exposure
from backend.workers.capabilities import CapabilityProbeRunner
from backend.workers.ingestion import OptionContract
from backend.domain.market import EventKind, Journal
from backend.workers.ingestion_lifecycle import IngestionLifecycle
from backend.adapters.webull.contracts import OptionContractChoice, WebullOptionContractLookup
from backend.adapters.webull.probe import WebullClient, WebullCredentials


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(slots=True)
class ImportDraft:
    import_id: str
    account_id: str
    source: ImportSource
    expected_version: int
    rows: tuple[ImportRow, ...]
    review_required: bool
    observed_at: datetime


class LocalApiService:
    """Browser-facing market settings and deterministic position operations."""

    def __init__(self, capability_runner: CapabilityProbeRunner | None = None, ingestion: IngestionLifecycle | None = None, contract_lookup: WebullOptionContractLookup | None = None, journal: Journal | None = None, monitor_store=None, monitor=None) -> None:
        self._monitor_store, self._monitor = monitor_store, monitor
        self._snapshots: dict[str, PositionSnapshot] = {}
        self._drafts: dict[str, ImportDraft] = {}
        self._capability_runner = capability_runner or CapabilityProbeRunner()
        self._capability_report: dict[str, object] | None = None
        self._ingestion = ingestion or IngestionLifecycle()
        self._journal = journal
        self._contract_lookup = contract_lookup
        # The provider's contract-list endpoint returns an underlying's entire
        # static inventory. Retain that inventory locally so opening several
        # expiries does not repeat that provider request.
        self._option_chain_cache: dict[str, tuple[OptionContractChoice, ...]] = {}
        self._option_chain_cached_at: dict[str, float] = {}
        self._instrument_catalog: list[dict[str, str]] = []
        self._instrument_catalog_at = 0.0

    def _catalog_rows(self) -> list[dict[str, str]]:
        with self._monitor_store.database.connect() as db:
            return [dict(row) for row in db.execute("SELECT symbol, name, sub_category, status FROM instrument_catalog ORDER BY symbol")]

    def refresh_instrument_catalog(self) -> dict[str, object]:
        client = getattr(self._monitor, "client", None)
        if client is None or not hasattr(client, "list_stock_instruments"):
            raise ValueError("Webull instrument catalog is unavailable")
        rows, cursor, seen = [], None, set()
        while True:
            response = client.list_stock_instruments(cursor)
            if response.status != 200:
                raise ValueError(f"Webull instrument catalog failed (HTTP {response.status})")
            body = response.body if isinstance(response.body, dict) else {}
            items = body.get("data", body.get("result", []))
            for item in items if isinstance(items, list) else []:
                if isinstance(item, dict) and item.get("symbol"):
                    rows.append({"symbol": str(item["symbol"]).upper(), "name": str(item.get("name", "")), "sub_category": str(item.get("sub_category", item.get("category", "US_STOCK"))), "status": str(item.get("status", ""))})
            cursor = body.get("pagination_key")
            if not cursor or cursor in seen: break
            seen.add(cursor)
        self._instrument_catalog = list({item["symbol"]: item for item in rows}.values())
        self._instrument_catalog_at = time.time()
        updated_at = datetime.fromtimestamp(self._instrument_catalog_at, UTC).isoformat()
        with self._monitor_store.database.connect() as db:
            db.executemany("INSERT OR REPLACE INTO instrument_catalog(symbol,name,sub_category,status,updated_at) VALUES (?,?,?,?,?)", [(item["symbol"], item["name"], item["sub_category"], item["status"], updated_at) for item in self._instrument_catalog])
            db.commit()
        return {"count": len(self._instrument_catalog), "updated_at": updated_at}

    def search_instrument_catalog(self, query: str = "") -> dict[str, object]:
        if not self._instrument_catalog:
            self._instrument_catalog = self._catalog_rows()
            self._instrument_catalog_at = time.time()
        if not self._instrument_catalog or time.time() - self._instrument_catalog_at > 86400:
            self.refresh_instrument_catalog()
        needle = query.strip().upper()
        rows = [item for item in self._instrument_catalog if not needle or needle in item["symbol"] or needle in item["name"].upper()]
        return {"instruments": rows[:50], "updated_at": datetime.fromtimestamp(self._instrument_catalog_at, UTC).isoformat()}

    def capabilities(self) -> dict[str, object]:
        if self._capability_report is not None:
            return self._capability_report
        return {
            "generated_at": utc_now().isoformat(),
            "source": "local_fallback",
            "capabilities": {
                "authentication": {"state": "unknown"},
                "stock_snapshot": {"state": "unknown"},
                "option_snapshot": {"state": "unknown"},
            },
        }

    def refresh_capabilities(self) -> dict[str, object]:
        self._capability_report = self._capability_runner.run()
        return self._capability_report

    def ingestion_status(self) -> dict[str, object]:
        if self._monitor is not None:
            return self._monitor.status()
        status = self._ingestion.status()
        view = status.view()
        now = utc_now()
        view["stock"] = self._feed_view(status.last_stock, status.stock_last_activity_at, status.last_failure, now, "stock", status.state == "running")
        view["options"] = self._feed_view(status.last_options, status.options_last_activity_at, status.last_failure, now, "options", status.state == "running")
        return view

    @staticmethod
    def _feed_view(raw: dict[str, object] | None, activity_at: datetime | None, failure: str | None, now: datetime, source: str, running: bool) -> dict[str, object]:
        values = raw or {}
        failed = bool(failure and failure.startswith(f"{source}:"))
        active = activity_at is not None
        state = "unavailable" if not running or failed else "healthy" if active else "degraded"
        freshness = max(0, round((now - activity_at).total_seconds(), 1)) if activity_at else None
        return {
            "state": state,
            "last_event_at": activity_at.isoformat() if activity_at else None,
            "freshness_seconds": freshness,
            "reconnects": int(values.get("reconnect_required", False)),
            "duplicates": int(values.get("deduplicated_events", 0)),
            "gaps": int(values.get("gaps_recorded", 0)),
            "requested_contracts": int(values.get("requested_contracts", 0)),
            "polled_contracts": int(values.get("polled_contracts", 0)),
            "effective_cycle_seconds": values.get("effective_cycle_seconds"),
        }

    def biggest_trades(self, ticker: str | None = None, asset_type: str | None = None, limit: int = 20) -> dict[str, object]:
        if self._monitor_store is not None:
            return self._monitor_store.biggest(self.watch_settings(), self._monitor.resolved_options() if self._monitor else [], ticker.strip().upper() if ticker else None, asset_type, limit)
        status = self._ingestion.status()
        watched = status.stock_symbols
        selected = ticker.strip().upper() if ticker else None
        if selected is not None and selected not in watched:
            raise ValueError("ticker must be in the watched stock list")
        if limit < 1 or limit > 20:
            raise ValueError("limit must be between 1 and 20")
        if asset_type not in {None, "stock", "option"}:
            raise ValueError("asset_type must be stock or option")
        journal = self._journal or getattr(self._ingestion.operations, "journal", None)
        entries = () if journal is None else journal.replay()
        rows = [event for event in entries if event.kind is EventKind.EXECUTION and event.underlying in watched and (selected is None or event.underlying == selected) and (asset_type is None or event.asset_type == asset_type) and event.notional is not None]
        rows.sort(key=lambda event: (event.notional or Decimal("0"), event.event_time), reverse=True)
        return {"watched_tickers": list(watched), "ticker": selected, "asset_type": asset_type, "trades": [
            {"id": str(event.offset), "ticker": event.underlying, "instrument": event.instrument_id, "asset_type": event.asset_type,
             "quantity": decimal_text(event.quantity), "price": decimal_text(event.price), "notional": decimal_text(event.notional),
             "observed_at": event.event_time.isoformat(), "source_mode": str(event.provenance.source_mode)}
            for event in rows[:limit]
        ]}

    def add_watched_ticker(self, ticker: str, include_option_chain: bool = False) -> dict[str, object]:
        """Add a stock to the panel's scope and the active feed, if running."""
        symbol = re.sub(r"\s+", "-", ticker.strip().upper())
        if not re.fullmatch(r"[A-Z][A-Z.-]{0,11}", symbol):
            raise ValueError("ticker must use letters, dots, or hyphens")
        client = getattr(self._monitor, "client", None)
        validator = getattr(client, "validate_stock_symbol", None)
        if validator is not None:
            response = validator(symbol)
            if response.status != 200:
                raise ValueError(f"Webull could not resolve {symbol} (HTTP {response.status})")
            body = response.body
            rows = body if isinstance(body, list) else body.get("data", body.get("result", [])) if isinstance(body, dict) else []
            if not any(isinstance(row, dict) and str(row.get("symbol", "")).upper() == symbol for row in rows):
                raise ValueError(f"Webull did not return a tradable instrument for {symbol}")
        if self._monitor_store is not None:
            current = self.watch_settings()
            current["stock_symbols"] = list(dict.fromkeys([*current["stock_symbols"], symbol]))
            if include_option_chain:
                # Warrants and other non-option securities can still be watched
                # as stocks; only retain a chain when Webull lists contracts.
                chain_ok = True
                if client is not None and hasattr(client, "list_option_contracts"):
                    chain_response = client.list_option_contracts(symbol)
                    chain_body = chain_response.body if chain_response.status == 200 else {}
                    chain_rows = chain_body.get("data", chain_body.get("result", [])) if isinstance(chain_body, dict) else []
                    chain_ok = bool(chain_rows)
                if chain_ok:
                    current["option_chains"] = list(dict.fromkeys([*current["option_chains"], symbol]))
            self.save_watch_settings(current)
        else:
            self._ingestion.add_stock_symbol(symbol)
        return self.biggest_trades()

    def watch_settings(self):
        return self._monitor_store.settings()

    def query_trades(self, query):
        return self._monitor_store.biggest(self.watch_settings(), self._monitor.resolved_options() if self._monitor else [], query=query)

    def export_trades(self, query):
        return self._monitor_store.trades_csv(self.watch_settings(), self._monitor.resolved_options() if self._monitor else [], query)

    def save_watch_settings(self, payload):
        return self._monitor_store.save_settings(payload)

    def start_ingestion(self, stock_symbols: list[str], option_contracts: list[dict[str, object]]) -> dict[str, object]:
        contracts = [OptionContract(required_text(value, "instrument_id"), required_text(value, "underlying")) for value in option_contracts]
        self._ingestion.start_continuously(stock_symbols, contracts)
        return self.ingestion_status()

    def stop_ingestion(self) -> dict[str, object]:
        if self._monitor is not None:
            return self.ingestion_status()
        self._ingestion.stop()
        return self.ingestion_status()

    def option_expirations(self, underlying: str) -> dict[str, object]:
        symbol, choices = self._option_chain(underlying)
        return {"underlying": symbol, "expirations": sorted({choice.expiry for choice in choices if choice.expiry is not None})}

    def option_contracts(self, underlying: str, expiry: str | None = None) -> dict[str, object]:
        symbol, choices = self._option_chain(underlying)
        if expiry is not None:
            try:
                requested_expiry = datetime.strptime(expiry, "%Y-%m-%d").date().isoformat()
            except ValueError as error:
                raise ValueError("expiry must use YYYY-MM-DD") from error
            choices = tuple(choice for choice in choices if choice.expiry == requested_expiry)
        return {"underlying": symbol, "contracts": [choice.as_dict() for choice in choices]}

    def _option_chain(self, underlying: str) -> tuple[str, tuple[OptionContractChoice, ...]]:
        symbol = underlying.strip().upper()
        if symbol in self._option_chain_cache and time.monotonic() - self._option_chain_cached_at.get(symbol, 0) < 900:
            return symbol, self._option_chain_cache[symbol]
        if self._contract_lookup is None:
            self._contract_lookup = WebullOptionContractLookup(WebullClient(WebullCredentials.from_local_env()))
        choices = self._contract_lookup.list(symbol)
        self._option_chain_cache[symbol] = choices
        self._option_chain_cached_at[symbol] = time.monotonic()
        return symbol, choices

    def current_snapshot(self, account_id: str) -> PositionSnapshot:
        try:
            return self._snapshots[account_id]
        except KeyError as error:
            raise KeyError("position snapshot not found") from error

    def create_draft(self, payload: dict[str, object]) -> ImportDraft:
        account_id = required_text(payload, "account_id")
        source = ImportSource(str(payload.get("source", "ocr")))
        current = self._snapshots.get(account_id) or PositionSnapshot(account_id, 0, utc_now(), ImportSource.MANUAL, ())
        expected_version = int(payload.get("expected_position_version", current.version))
        rows, review_required = parse_rows(payload.get("rows"), default_observed_at=utc_now())
        draft = ImportDraft(str(uuid4()), account_id, source, expected_version, rows, review_required, utc_now())
        self._drafts[draft.import_id] = draft
        return draft

    def update_draft(self, import_id: str, payload: dict[str, object]) -> ImportDraft:
        draft = self._drafts[import_id]
        rows, review_required = parse_rows(payload.get("rows"), default_observed_at=draft.observed_at)
        updated = ImportDraft(draft.import_id, draft.account_id, draft.source, draft.expected_version, rows, review_required, draft.observed_at)
        self._drafts[import_id] = updated
        return updated

    def commit_draft(self, import_id: str) -> PositionSnapshot:
        draft = self._drafts[import_id]
        if draft.review_required:
            raise ValueError("draft has unresolved review fields")
        current = self._snapshots.get(draft.account_id) or PositionSnapshot(draft.account_id, 0, draft.observed_at, ImportSource.MANUAL, ())
        result = reconcile_import(current, draft.rows, expected_version=draft.expected_version, source=draft.source, observed_at=utc_now())
        self._snapshots[draft.account_id] = result.snapshot
        return result.snapshot

    def exposure(self, account_id: str) -> dict[str, object]:
        report = calculate_exposure(self.current_snapshot(account_id))
        return {
            "snapshot_version": report.snapshot_version,
            "is_complete": report.is_complete,
            "by_underlying": [
                {
                    "underlying": item.underlying,
                    "known_delta_shares": decimal_text(item.known_delta_shares),
                    "gross_known_delta_shares": decimal_text(item.gross_known_delta_shares),
                    "net_delta_dollars": decimal_text(item.net_delta_dollars),
                    "gross_delta_dollars": decimal_text(item.gross_delta_dollars),
                    "is_complete": item.is_complete,
                    "unknown_instrument_ids": list(item.unknown_instrument_ids),
                }
                for item in report.by_underlying
            ],
        }

    def suggestions(self, account_id: str) -> dict[str, object]:
        snapshot = self.current_snapshot(account_id)
        exposure = calculate_exposure(snapshot)
        if not exposure.is_complete:
            return {"status": "abstain", "reason": "exposure_incomplete", "snapshot_version": snapshot.version, "candidates": []}
        candidates: list[dict[str, object]] = [{"id": "hold", "action": "hold", "snapshot_version": snapshot.version}]
        for position in snapshot.positions:
            if position.asset_type == "stock":
                quantity = abs(position.quantity) / Decimal("2")
                if quantity > 0:
                    candidates.append({
                        "id": f"reduce-{position.instrument_id}", "action": "reduce",
                        "instrument_id": position.instrument_id,
                        "side": "sell" if position.quantity > 0 else "buy_to_cover",
                        "quantity": decimal_text(quantity), "snapshot_version": snapshot.version,
                    })
        return {"status": "deterministic_candidates", "snapshot_version": snapshot.version, "candidates": candidates}


def required_text(payload: dict[str, object], key: str) -> str:
    value = str(payload.get(key, "")).strip()
    if not value:
        raise ValueError(f"{key} is required")
    return value


def parse_datetime(value: object, default: datetime) -> datetime:
    if value is None:
        return default
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("timestamps must be timezone-aware")
    return parsed.astimezone(UTC)


def parse_rows(value: object, *, default_observed_at: datetime) -> tuple[tuple[ImportRow, ...], bool]:
    if not isinstance(value, list):
        raise ValueError("rows must be a list")
    rows: list[ImportRow] = []
    needs_review = False
    for raw in value:
        if not isinstance(raw, dict):
            raise ValueError("each row must be an object")
        instrument_id = required_text(raw, "instrument_id")
        review_fields = raw.get("requires_review", [])
        if not isinstance(review_fields, list):
            raise ValueError("requires_review must be a list")
        needs_review = needs_review or bool(review_fields)
        if raw.get("explicit_close") is True:
            rows.append(ImportRow(None, instrument_id, explicit_close=True))
            continue
        position = Position(
            instrument_id=instrument_id,
            underlying=required_text(raw, "underlying"),
            asset_type=required_text(raw, "asset_type"),
            quantity=Decimal(required_text(raw, "quantity")),
            observed_at=parse_datetime(raw.get("observed_at"), default_observed_at),
            price=optional_decimal(raw.get("price")),
            underlying_price=optional_decimal(raw.get("underlying_price")),
            multiplier=optional_decimal(raw.get("multiplier")),
            delta=optional_decimal(raw.get("delta")),
        )
        rows.append(ImportRow(position, instrument_id))
    return tuple(rows), needs_review


def optional_decimal(value: object) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def decimal_text(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")

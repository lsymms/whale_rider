"""Backend-owned watch discovery, startup history, and continuously paced ingestion."""
from __future__ import annotations

from datetime import UTC, datetime
from threading import Event, RLock, Thread
import time

from backend.adapters.webull.contracts import _contract_items, _choice
from backend.adapters.webull.market import normalize_webull_tick
from backend.domain.market import SourceMode
from backend.storage import RuleStore, SqliteOutbox
from backend.workers.alert_evaluation import PersistentAlertWorker


def tick_items(body):
    """Unwrap Webull tick responses without confusing symbol wrappers with trades."""
    if isinstance(body, list):
        return [tick for item in body for tick in tick_items(item)]
    if isinstance(body, dict):
        if "price" in body:
            return [body]
        for key in ("ticks", "items", "data", "result"):
            if isinstance(body.get(key), (dict, list)):
                return tick_items(body[key])
    return []


class BackendMonitor:
    def __init__(self, store, client=None, interval=1.3):
        self.store, self.client, self.interval = store, client, interval
        self._stop = Event()
        self._lock = RLock()
        self._threads = []
        self._chains = {}
        self._discovery_errors = {}
        self._started = None
        self._feeds = {asset: {"state": "unavailable", "last_event_at": None, "last_attempt_at": None} for asset in ("stock", "options")}
        self._history = {}
        self._alert_worker = PersistentAlertWorker(RuleStore(store.database), SqliteOutbox(store.database))

    def start(self):
        if self.client is None:
            return
        self._started = datetime.now(UTC).isoformat()
        # Seed underlying stocks first so a restart catches the newest available
        # stock window before slower option-chain discovery begins.
        for name, target in (("stock", lambda: self._poll("stock")), ("chains", self._discover), ("options", lambda: self._poll("option"))):
            thread = Thread(target=target, name=f"watch-{name}", daemon=True)
            self._threads.append(thread)
            thread.start()

    def stop(self):
        self._stop.set()
        # HTTP transport is bounded to 15 seconds. No worker survives lifespan exit.
        for thread in self._threads:
            thread.join()
        self._threads.clear()

    def resolved_options(self):
        settings = self.store.settings()
        with self._lock:
            contracts = {item["instrument_id"]: item for symbol in settings["option_chains"] for item in self._chains.get(symbol, [])}
            inventory = {item["instrument_id"]: item for symbol in {c["underlying"] for c in settings["option_contracts"]} for item in self._chains.get(symbol, [])}
        for item in settings["option_contracts"]:
            contracts.setdefault(item["instrument_id"], inventory.get(item["instrument_id"], item))
        return list(contracts.values())

    def _discovery_symbols(self):
        settings = self.store.settings()
        return list(dict.fromkeys(settings["option_chains"] + [item["underlying"] for item in settings["option_contracts"]]))

    def _discover(self):
        due = {}
        while not self._stop.is_set():
            symbols = self._discovery_symbols()
            for removed in set(due) - set(symbols):
                due.pop(removed)
                with self._lock:
                    self._chains.pop(removed, None)
                    self._discovery_errors.pop(removed, None)
            for symbol in symbols:
                if self._stop.is_set():
                    return
                if time.monotonic() < due.get(symbol, 0):
                    continue
                try:
                    contracts = []
                    cursor, seen = None, set()
                    while not self._stop.is_set():
                        if symbol not in self._discovery_symbols():
                            break
                        response = self.client.list_option_contracts(symbol, pagination_key=cursor) if cursor else self.client.list_option_contracts(symbol)
                        if response.status != 200:
                            raise OSError(f"HTTP {response.status}")
                        for raw in _contract_items(response):
                            choice = _choice(raw, symbol)
                            if choice:
                                contracts.append({**choice.as_dict(), "metadata": raw})
                        cursor = response.body.get("pagination_key") if isinstance(response.body, dict) else None
                        if not cursor:
                            break
                        if cursor in seen:
                            raise ValueError("repeated option chain cursor")
                        seen.add(cursor)
                        if self._stop.wait(self.interval):
                            return
                    if self._stop.is_set():
                        return
                    if symbol not in self._discovery_symbols():
                        continue
                    if not contracts:
                        raise ValueError("no listed contracts returned")
                    with self._lock:
                        self._chains[symbol] = contracts
                        self._discovery_errors.pop(symbol, None)
                    self.store.enrich_contracts(contracts)
                    due[symbol] = time.monotonic() + 900
                except Exception as error:
                    with self._lock:
                        self._discovery_errors[symbol] = f"Contract discovery failed ({type(error).__name__}); retrying"
                    due[symbol] = time.monotonic() + 60
                if self._stop.wait(self.interval):
                    return
            self._stop.wait(1)

    def _poll(self, asset):
        key = "stock" if asset == "stock" else "options"
        due = {}
        while not self._stop.is_set():
            try:
                settings = self.store.settings()
                if asset == "stock":
                    # Watching an option chain also watches its underlying stock;
                    # seed that stock with the provider's latest tick window.
                    stock_symbols = list(dict.fromkeys(settings["stock_symbols"] + settings["option_chains"] + [item["underlying"] for item in settings["option_contracts"]]))
                    scope = [{"instrument_id": s, "underlying": s} for s in stock_symbols]
                else:
                    scope = self.resolved_options()
                identifiers = {item["instrument_id"] for item in scope}
                due = {identifier: when for identifier, when in due.items() if identifier in identifiers}
                ready = [item for item in scope if due.get(item["instrument_id"], 0) <= time.monotonic()]
                if not ready:
                    self._stop.wait(0.25)
                    continue
                item = min(ready, key=lambda c: due.get(c["instrument_id"], 0))
                identifier = item["instrument_id"]
                attempt = datetime.now(UTC).isoformat()
                with self._lock:
                    first = (asset, identifier) not in self._history
                    self._feeds[key]["last_attempt_at"] = attempt
                try:
                    source = ("restart_catchup" if self.store.has_ingestion_history(asset, identifier) else "startup_history") if first else "polled"
                    response = self.client.get_stock_ticks(identifier) if asset == "stock" else self.client.get_option_ticks(identifier)
                    if response.status != 200:
                        raise OSError(f"HTTP {response.status}")
                    ticks = tick_items(response.body)
                    now = datetime.now(UTC)
                    for tick in ticks:
                        try:
                            event = normalize_webull_tick(tick, asset_type=asset, received_at=now, source_mode=SourceMode.POLLED, instrument_id=identifier, underlying=item["underlying"])
                            self._alert_worker.process_event(event, now=now)
                        except (KeyError, TypeError, ValueError):
                            continue
                    envelope = {k: v for k, v in response.body.items() if k not in {"ticks", "items", "data", "result"}} if isinstance(response.body, dict) else {}
                    added = self.store.ingest(asset, identifier, item["underlying"], ticks, metadata=item.get("metadata"), feed_metadata=envelope, source=source)
                    coverage = {"state": "available_window", "received_ticks": len(ticks), "appended_ticks": added,
                                "ingestion_mode": source,
                                "last_attempt_at": attempt, "limit": 1000 if asset == "stock" else 1200,
                                "history_limit": "Latest available ticks only; provider exposes no tick history cursor or date parameters. Earlier history is unavailable through this endpoint.",
                                "complete_history": False}
                    self.store.record_coverage(asset, identifier, coverage)
                    with self._lock:
                        self._history[(asset, identifier)] = coverage
                        self._feeds[key].update(state="healthy" if ticks else "degraded", last_error=None)
                        if ticks:
                            self._feeds[key]["last_event_at"] = attempt
                except Exception as error:
                    message = str(error) if isinstance(error, OSError) and str(error).startswith("HTTP ") else type(error).__name__
                    coverage = {"state": "failed", "last_attempt_at": attempt, "error": message, "complete_history": False}
                    self.store.record_coverage(asset, identifier, coverage)
                    with self._lock:
                        self._feeds[key].update(state="unavailable", last_error=message)
                    due[identifier] = time.monotonic() + 60
                    # Back off the entire endpoint after quota/auth failures.
                    if message in {"HTTP 429", "HTTP 401", "HTTP 403"}:
                        self._stop.wait(60)
                else:
                    due[identifier] = time.monotonic() + max(10, len(scope) * self.interval)
                self._stop.wait(self.interval)
            except Exception as error:
                with self._lock:
                    self._feeds[key].update(state="unavailable", last_error=type(error).__name__)
                self._stop.wait(5)

    def status(self):
        settings = self.store.settings()
        contracts = self.resolved_options()
        with self._lock:
            feeds = {key: dict(value) for key, value in self._feeds.items()}
            history = dict(self._history)
            errors = dict(self._discovery_errors)
            pending_chains = [symbol for symbol in self._discovery_symbols() if symbol not in self._chains]
        active_stocks = set(settings["stock_symbols"] + settings["option_chains"] + [item["underlying"] for item in settings["option_contracts"]])
        active_options = {c["instrument_id"] for c in contracts}
        for key, feed in feeds.items():
            count = len(active_stocks) if key == "stock" else len(contracts)
            feed.update(requested_contracts=count, effective_cycle_seconds=max(10, count * self.interval),
                        polled_contracts=sum(1 for (asset, identifier) in history if (asset == "stock" and key == "stock" and identifier in active_stocks) or (asset == "option" and key == "options" and identifier in active_options)),
                        freshness_seconds=(datetime.now(UTC) - datetime.fromisoformat(feed["last_event_at"])).total_seconds() if feed["last_event_at"] else None)
        active = {("stock", s) for s in active_stocks} | {("option", c["instrument_id"]) for c in contracts}
        completed = len(active & history.keys())
        return {"state": "running" if self.client is not None and not self._stop.is_set() else "stopped",
                "stock_symbols": settings["stock_symbols"], "option_contracts": [c["instrument_id"] for c in contracts],
                "started_at": self._started, "stopped_at": None, **feeds,
                "managed_by": "backend", "configuration_error": None if self.client else "Webull credentials are not configured",
                "chain_errors": errors, "startup_history": {"completed_instruments": completed, "pending_instruments": len(active) - completed,
                "pending_chains": pending_chains,
                "complete_history": False, "description": "Maximum available recent ticks: 1,000 per stock and 1,200 per option. No older tick pagination is exposed."},
                "retention": {"per_instrument": self.store.retention, "order": "notional_desc"}}

"""Backend-owned watch discovery, startup history, and continuously paced ingestion."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from concurrent.futures import ThreadPoolExecutor
from collections import deque
from threading import Event, Lock, RLock, Thread
from uuid import NAMESPACE_URL, uuid5
import json
import os
import re
import time
import urllib.parse
import urllib.error
import urllib.request

from backend.adapters.webull.contracts import _contract_items, _choice
from backend.storage import RuleStore, SqliteOutbox
from backend.workers.alert_evaluation import PersistentAlertWorker, _money, _new_york_time, _option_description
from backend.adapters.telegram import DeliveryRejected, TelegramAdapter
from backend.domain.notifications import DeliveryKind, Notification
from backend.workers.delivery import DeliveryWorker
from backend.workers.telegram_markdown import code_table, escape_markdown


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
    def __init__(self, store, client=None, interval=1.3, notifications_enabled=None, oi_top_movers=None):
        self.store, self.client, self.interval = store, client, interval
        self._stop = Event()
        self._lock = RLock()
        self._threads = []
        self._chains = {}
        self._discovery_errors = {}
        self._started = None
        self._feeds = {asset: {"state": "unavailable", "last_event_at": None, "last_attempt_at": None} for asset in ("stock", "options")}
        self._history = {}
        environment = getattr(getattr(client, "credentials", None), "environment", "production")
        self._option_rate_limit = 27 if environment in {"sandbox", "uat", "test"} else 55
        self._option_workers = 6
        self._option_limiter = SlidingWindowLimiter(self._option_rate_limit, 60, self._stop)
        self._option_snapshot_limiter = SlidingWindowLimiter(self._option_rate_limit, 60, self._stop)
        self._stock_snapshot_limiter = SlidingWindowLimiter(self._option_rate_limit, 60, self._stop)
        self._alert_quote_cache = {}
        self._option_coverage = {}
        self._option_in_flight = {}
        self._option_request_times = deque(maxlen=1000)
        self._option_last_progress_at = None
        self._option_sweep_started_at = None
        self._option_sweep_seconds = None
        self._option_completed_sweeps = 0
        self._option_sweep_remaining = 0
        self._oi_collection_lock = Lock()
        self._oi_snapshot_cache = {}
        outbox = SqliteOutbox(store.database)
        self._outbox = outbox
        self._alert_worker = PersistentAlertWorker(RuleStore(store.database), outbox, enrich_event=self._enrich_alert_quote)
        self._notifications_enabled = notifications_enabled or (lambda: False)
        self._oi_top_movers = oi_top_movers or (lambda: 5)
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        self._notification_destination = chat_id
        self._delivery_worker = DeliveryWorker(outbox, TelegramAdapter(self._telegram_transport(token), test_destination_id=chat_id, test_delivery_enabled=True, live_delivery_enabled=True)) if token and chat_id else None

    def start(self):
        if self.client is None:
            return
        self._started = datetime.now(UTC).isoformat()
        # Seed underlying stocks first so a restart catches the newest available
        # stock window before slower option-chain discovery begins.
        for name, target in (("stock", lambda: self._poll("stock")), ("premarket", self._poll_premarket), ("chains", self._discover), ("options", self._poll_options), ("open-interest", self._collect_open_interest)):
            thread = Thread(target=target, name=f"watch-{name}", daemon=True)
            self._threads.append(thread)
            thread.start()
        if self._delivery_worker is not None:
            thread = Thread(target=self._deliver, name="alert-delivery", daemon=True)
            self._threads.append(thread)
            thread.start()

    @staticmethod
    def _telegram_transport(token):
        def alert_delivery_failure(destination, detail):
            text = f"⚠️ Whale Rider notification delivery failed\n{detail}"
            body = urllib.parse.urlencode({"chat_id": destination, "text": text}).encode()
            request = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=body, method="POST")
            try:
                with urllib.request.urlopen(request, timeout=10) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                if not payload.get("ok"):
                    raise OSError(str(payload.get("description") or "Telegram rejected the failure alert"))
            except Exception as alert_error:
                print(f"Telegram failure alert could not be delivered: {alert_error}", flush=True)

        def send(destination, message):
            body = urllib.parse.urlencode({"chat_id": destination, "text": message, "parse_mode": "MarkdownV2"}).encode()
            request = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=body, method="POST")
            try:
                with urllib.request.urlopen(request, timeout=10) as response:
                    payload = json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as error:
                response_text = error.read().decode("utf-8", errors="replace")
                detail = f"Telegram HTTP {error.code}: {response_text or error.reason}"
                print(detail, flush=True)
                if 400 <= error.code < 500 and error.code != 429:
                    alert_delivery_failure(destination, detail)
                    raise DeliveryRejected(detail) from error
                raise OSError(detail) from error
            except Exception as error:
                print(f"Telegram delivery error: {error}", flush=True)
                raise OSError(str(error)) from error
            if not payload.get("ok"):
                detail = f"Telegram rejected the notification: {payload.get('description') or 'unknown error'}"
                print(detail, flush=True)
                alert_delivery_failure(destination, detail)
                raise DeliveryRejected(detail)
            return str(payload.get("result", {}).get("message_id", ""))
        return send

    def _deliver(self):
        while not self._stop.is_set():
            if not self._notifications_enabled():
                self._stop.wait(1)
                continue
            try:
                delivered = self._delivery_worker.deliver_one(datetime.now(UTC))
            except Exception:
                delivered = None
            self._stop.wait(0.1 if delivered is not None else 1)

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
                    discovered_at = datetime.now(UTC)
                    self.store.record_option_contracts(
                        contracts, discovered_at.isoformat(), _new_york_time(discovered_at).date().isoformat()
                    )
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
                    envelope = {k: v for k, v in response.body.items() if k not in {"ticks", "items", "data", "result"}} if isinstance(response.body, dict) else {}
                    added = self.store.ingest(asset, identifier, item["underlying"], ticks, metadata=item.get("metadata"), feed_metadata=envelope, source=source,
                                              on_append=lambda event: self._alert_worker.process_event(event, now=datetime.now(UTC)))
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

    def _poll_options(self):
        """Finish a full rotation before repeating a contract, including after failures."""
        scope, pending, round_ids, futures = {}, deque(), set(), {}
        next_scope_refresh = 0
        with ThreadPoolExecutor(max_workers=self._option_workers, thread_name_prefix="option-http") as pool:
            while not self._stop.is_set():
                try:
                    if time.monotonic() >= next_scope_refresh:
                        scope = {item["instrument_id"]: item for item in self.resolved_options()}
                        with self._lock:
                            missing = set(scope) - self._option_coverage.keys()
                        if missing:
                            checkpoints = self.store.option_polling_coverage(missing)
                            with self._lock:
                                for identifier in missing:
                                    self._option_coverage.setdefault(identifier, checkpoints.get(identifier, {}))
                        pending = deque(identifier for identifier in pending if identifier in scope)
                        if round_ids:
                            # New contracts join this sweep; removed contracts leave it.
                            pending.extend(sorted(set(scope) - round_ids))
                            round_ids.update(scope)
                        next_scope_refresh = time.monotonic() + .5
                    for future in list(futures):
                        if future.done():
                            futures.pop(future)
                            future.result()  # Surface unexpected failures instead of losing them.
                    if not pending and not futures:
                        now = datetime.now(UTC)
                        with self._lock:
                            if self._option_sweep_started_at is not None and round_ids:
                                self._option_sweep_seconds = (now - self._option_sweep_started_at).total_seconds()
                                self._option_completed_sweeps += 1
                            self._option_sweep_started_at = now if scope else None
                            coverage = dict(self._option_coverage)
                        # Restart with never-checked and oldest contracts first.
                        pending = deque(sorted(scope, key=lambda identifier: (
                            _timestamp(coverage.get(identifier, {}).get("last_attempt_at")), identifier
                        )))
                        round_ids = set(scope)
                    while pending and len(futures) < self._option_workers and not self._stop.is_set():
                        identifier = pending.popleft()
                        if identifier not in scope:
                            continue
                        with self._lock:
                            self._option_in_flight[identifier] = datetime.now(UTC)
                        futures[pool.submit(self._poll_one_option, scope[identifier])] = identifier
                    with self._lock:
                        self._option_sweep_remaining = len(pending) + len(futures)
                    self._stop.wait(.05 if futures else .25)
                except Exception as error:
                    with self._lock:
                        self._feeds["options"].update(state="unavailable", last_error=type(error).__name__)
                    self._stop.wait(2)

    def _enrich_alert_quote(self, event):
        """Fetch current quotes only for triggered alerts, never infer historical bid/ask."""
        details = dict(event.trade_details)
        if all(any(details.get(key) for key in aliases) for aliases in (
            ("bid", "bid_price", "bidPrice"), ("ask", "ask_price", "askPrice"),
            ("bid_size", "bidSize"), ("ask_size", "askSize"),
        )):
            return event
        key = (event.asset_type, event.instrument_id)
        with self._lock:
            cached = self._alert_quote_cache.get(key)
        if cached is not None and time.monotonic() - cached[0] < 10:
            return replace(event, trade_details=event.trade_details + cached[1])
        limiter = self._option_snapshot_limiter if event.asset_type == "option" else self._stock_snapshot_limiter
        if not limiter.try_acquire():
            return replace(event, trade_details=event.trade_details + (("quote_lookup", "Unavailable (quote request limit reached)"),))
        fields = []
        try:
            response = self.client.get_option_snapshots([event.instrument_id]) if event.asset_type == "option" else self.client.validate_stock_symbol(event.instrument_id)
            if response.status == 429:
                limiter.pause(60)
            if response.status != 200:
                raise OSError("Quote request failed")
            body = response.body
            rows = body if isinstance(body, list) else body.get("data", body.get("result", [])) if isinstance(body, dict) else []
            snapshot = next((item for item in rows if isinstance(item, dict) and item.get("symbol") == event.instrument_id), None)
            if snapshot is None:
                raise ValueError("Quote missing from response")
            for name in ("bid", "ask", "bid_size", "ask_size"):
                try:
                    value = Decimal(str(snapshot.get(name)))
                    if value.is_finite() and value >= 0:
                        fields.append(("snapshot_" + name, format(value, "f")))
                except (InvalidOperation, ValueError):
                    pass
            if not any(name in {"snapshot_bid", "snapshot_ask"} for name, _ in fields):
                raise ValueError("Snapshot has no bid/ask")
            quote_time = snapshot.get("quote_time")
            if quote_time is not None:
                try:
                    observed = datetime.fromtimestamp(float(quote_time) / 1000, UTC)
                    fields.append(("snapshot_quote_time", observed.isoformat()))
                except (ValueError, TypeError, OverflowError, OSError):
                    pass
            fields.append(("snapshot_retrieved_at", datetime.now(UTC).isoformat()))
            fields.append(("snapshot_source", f"Webull {event.asset_type} snapshot"))
            try:
                delay = Decimal(str(snapshot.get("delay_minutes")))
                if delay.is_finite() and delay >= 0:
                    fields.append(("snapshot_delay_minutes", format(delay, "f")))
            except (InvalidOperation, ValueError):
                pass
        except Exception:
            fields = [("quote_lookup", "Unavailable (quote lookup failed)")]
        fields = tuple(fields)
        with self._lock:
            if len(self._alert_quote_cache) >= 2048:
                self._alert_quote_cache = {key: value for key, value in self._alert_quote_cache.items() if time.monotonic() - value[0] < 10}
            self._alert_quote_cache[key] = (time.monotonic(), fields)
        return replace(event, trade_details=event.trade_details + fields)

    def _poll_one_option(self, item):
        identifier = item["instrument_id"]
        try:
            if not self._option_limiter.acquire():
                return
            attempt_dt = datetime.now(UTC)
            attempt = attempt_dt.isoformat()
            with self._lock:
                first = ("option", identifier) not in self._history
                self._feeds["options"]["last_attempt_at"] = attempt
                self._option_request_times.append(attempt_dt)
            source = ("restart_catchup" if self.store.has_ingestion_history("option", identifier) else "startup_history") if first else "polled"
            response = self.client.get_option_ticks(identifier)
            if response.status != 200:
                raise OSError(f"HTTP {response.status}")
            ticks = tick_items(response.body)
            envelope = {k: v for k, v in response.body.items() if k not in {"ticks", "items", "data", "result"}} if isinstance(response.body, dict) else {}
            added = self.store.ingest("option", identifier, item["underlying"], ticks, metadata=item.get("metadata"), feed_metadata=envelope, source=source,
                                      on_append=lambda event: self._alert_worker.process_event(event, now=datetime.now(UTC)))
            coverage = {"state": "available_window", "received_ticks": len(ticks), "appended_ticks": added, "ingestion_mode": source,
                        "last_attempt_at": attempt, "limit": 1200, "history_limit": "Latest available ticks only; provider exposes no tick history cursor or date parameters. Earlier history is unavailable through this endpoint.", "complete_history": False, "last_success_at": attempt}
            self.store.record_coverage("option", identifier, coverage)
            with self._lock:
                self._option_coverage[identifier] = coverage
                self._history[("option", identifier)] = coverage
                self._feeds["options"].update(state="healthy" if ticks else "degraded", last_error=None)
                if ticks:
                    self._feeds["options"]["last_event_at"] = attempt
        except Exception as error:
            message = str(error) if isinstance(error, OSError) and str(error).startswith("HTTP ") else type(error).__name__
            attempt = datetime.now(UTC).isoformat()
            with self._lock:
                previous = self._option_coverage.get(identifier, {})
                last_success = previous.get("last_success_at") or (previous.get("last_attempt_at") if previous.get("state") == "available_window" else None)
            coverage = {"state": "failed", "last_attempt_at": attempt, "last_success_at": last_success, "error": message, "complete_history": False}
            self.store.record_coverage("option", identifier, coverage)
            with self._lock:
                self._option_coverage[identifier] = coverage
                self._feeds["options"].update(state="unavailable", last_error=message)
            if message in {"HTTP 429", "HTTP 401", "HTTP 403"}:
                self._option_limiter.pause(60)
        finally:
            with self._lock:
                self._option_in_flight.pop(identifier, None)
                self._option_last_progress_at = datetime.now(UTC)

    def _poll_premarket(self):
        """Persist one-minute PRE bars as clearly labeled summarized ticks."""
        while not self._stop.is_set():
            now = _new_york_time(datetime.now(UTC))
            if now.weekday() >= 5 or not ((4, 0) <= (now.hour, now.minute) < (10, 0)):
                self._stop.wait(60)
                continue
            settings = self.store.settings()
            symbols = list(dict.fromkeys(settings["stock_symbols"] + settings["option_chains"] + [item["underlying"] for item in settings["option_contracts"]]))
            if not symbols:
                self._stop.wait(30)
                continue
            try:
                response = self.client.get_stock_premarket_bars(symbols)
                if response.status != 200:
                    raise OSError(f"HTTP {response.status}")
                groups = response.body.get("result", []) if isinstance(response.body, dict) else []
                for group in groups:
                    if not isinstance(group, dict):
                        continue
                    symbol = str(group.get("symbol", "")).strip().upper()
                    if symbol not in symbols:
                        continue
                    ticks = []
                    for bar in group.get("result", []):
                        if not isinstance(bar, dict) or str(bar.get("trading_session", bar.get("trading_sessions", ""))).upper() != "PRE":
                            continue
                        ticks.append({"id": f"summary:PRE:M1:{bar.get('time')}", "time": bar.get("time"), "price": bar.get("close"),
                                      "volume": bar.get("volume"), "side": "N", "summarized_tick": True,
                                      "summary_interval": "M1", "trading_session": "PRE", "open": bar.get("open"),
                                      "high": bar.get("high"), "low": bar.get("low"), "close": bar.get("close")})
                    self.store.ingest("stock", symbol, symbol, ticks, source="premarket_summary",
                                      feed_metadata={"summarized_tick": True, "summary_interval": "M1", "trading_session": "PRE"})
            except Exception:
                pass
            self._stop.wait(30)

    def _collect_open_interest(self):
        """Capture one post-open OI value per watched contract and trading day."""
        while not self._stop.is_set():
            now = _new_york_time(datetime.now(UTC))
            if now.weekday() >= 5 or (now.hour, now.minute) < (9, 45):
                self._stop.wait(60)
                continue
            sample_date = now.date().isoformat()
            self.collect_open_interest(sample_date)
            self._stop.wait(300)

    def collect_open_interest(self, sample_date):
        """Collect missing daily values on the backend that owns the database."""
        with self._oi_collection_lock:
            self._oi_snapshot_cache = {sample_date: self._oi_snapshot_cache.get(sample_date, {})}
            snapshot_cache = self._oi_snapshot_cache[sample_date]
            contracts = self.resolved_options()
            missing = set(self.store.open_interest_missing((item["instrument_id"] for item in contracts), sample_date))
            pending = [item for item in contracts if item["instrument_id"] in missing]
            limiter = self._option_snapshot_limiter
            saved = 0
            failures = 0
            for start in range(0, len(pending), 20):
                if not limiter.acquire():
                    break
                batch = pending[start:start + 20]
                try:
                    response = self.client.get_option_snapshots([item["instrument_id"] for item in batch])
                    if response.status == 429:
                        limiter.pause(60)
                        failures += 1
                        continue
                    if response.status != 200:
                        failures += 1
                        continue
                    body = response.body
                    snapshots = body if isinstance(body, list) else body.get("data", body.get("result", [])) if isinstance(body, dict) else []
                    for item in snapshots:
                        if isinstance(item, dict) and item.get("symbol"):
                            snapshot_cache[str(item["symbol"]).strip().upper()] = item
                    saved += self.store.save_open_interest(batch, snapshots, sample_date, datetime.now(UTC).isoformat())
                except Exception:
                    failures += 1
            remaining = len(self.store.open_interest_missing((item["instrument_id"] for item in contracts), sample_date))
            queued = False
            today = _new_york_time(datetime.now(UTC)).date().isoformat()
            catalog = self.store.open_interest_catalog(contracts)
            sampled_catalog = [item for item in catalog if item.get("latest_sample_date") == sample_date]
            if sample_date == today and self._notification_destination and sampled_catalog:
                lead_key = f"oi-summary:{sample_date}:top-movers:v3"
                try:
                    self._outbox.get(str(uuid5(NAMESPACE_URL, lead_key)))
                    lead_exists = True
                except KeyError:
                    lead_exists = False
                if not lead_exists:
                    changed = {
                        item["instrument"] for item in sampled_catalog
                        if item.get("open_interest_change") not in (None, 0) and item["instrument"] not in snapshot_cache
                    }
                    changed_contracts = [item for item in contracts if item["instrument_id"] in changed]
                    for start in range(0, len(changed_contracts), 20):
                        if not limiter.acquire():
                            break
                        try:
                            response = self.client.get_option_snapshots([
                                item["instrument_id"] for item in changed_contracts[start:start + 20]
                            ])
                            if response.status == 429:
                                limiter.pause(60)
                                failures += 1
                                continue
                            if response.status != 200:
                                failures += 1
                                continue
                            body = response.body
                            snapshots = body if isinstance(body, list) else body.get("data", body.get("result", [])) if isinstance(body, dict) else []
                            for item in snapshots:
                                if isinstance(item, dict) and item.get("symbol"):
                                    snapshot_cache[str(item["symbol"]).strip().upper()] = item
                        except Exception:
                            failures += 1
                new_strikes = self.store.new_option_contracts(
                    sample_date, (item["instrument_id"] for item in contracts)
                )
                movers = open_interest_movers(contracts, list(snapshot_cache.values()), sampled_catalog, self._oi_top_movers())
                prices = self.store.option_polling_state(item["instrument_id"] for item in contracts)["underlying_prices"]
                expirations = expiration_open_interest_summary(sampled_catalog, prices)
                now = datetime.now(UTC)
                messages = render_open_interest_notifications(
                    sample_date, movers, expirations,
                    coverage=(len(sampled_catalog), len(contracts)),
                    new_strikes=new_strikes,
                )
                for index, message in enumerate(messages, start=1):
                    # Version the lead message independently so a formatting fix can
                    # be re-queued without duplicating already delivered tables.
                    key = lead_key if index == 1 else f"oi-summary:{sample_date}:part:{index}"
                    notice = Notification(
                        notification_id=str(uuid5(NAMESPACE_URL, key)), idempotency_key=key, kind=DeliveryKind.ALERT,
                        destination_id=self._notification_destination, text=message,
                        created_at=now + timedelta(milliseconds=index), expires_at=now + timedelta(hours=12),
                    )
                    queued = self._outbox.enqueue(notice).state.value == "pending" or queued
                self._oi_snapshot_cache.pop(sample_date, None)
            return {"sample_date": sample_date, "requested": len(pending), "saved": saved, "remaining": remaining, "failed_batches": failures, "notification_queued": queued}

    def _option_health(self, identifiers, now=None):
        """Measure whole-universe coverage independently of the last successful request."""
        now = now or datetime.now(UTC)
        identifiers = set(identifiers)
        expected = max(60, len(identifiers) * 60 / self._option_rate_limit)
        with self._lock:
            coverage = {identifier: self._option_coverage.get(identifier, {}) for identifier in identifiers}
            in_flight = dict(self._option_in_flight)
            requests = list(self._option_request_times)
            sweep_start = self._option_sweep_started_at
            sweep_seconds = self._option_sweep_seconds
            sweeps = self._option_completed_sweeps
            remaining = self._option_sweep_remaining
            progress = self._option_last_progress_at
        successes = {
            identifier: _timestamp(value.get("last_success_at") or
                (value.get("last_attempt_at") if value.get("state") == "available_window" else None))
            for identifier, value in coverage.items()
        }
        unknown = sum(value == datetime.min.replace(tzinfo=UTC) for value in successes.values())
        oldest = min(successes, key=lambda identifier: (successes[identifier], identifier)) if successes else None
        oldest_time = successes.get(oldest)
        age = max(0, (now - oldest_time).total_seconds()) if oldest_time and oldest_time.year > 1 else None
        elapsed = max(0, (now - sweep_start).total_seconds()) if sweep_start else None
        # Allow one quota window and bounded HTTP/ingestion work before flagging a stall.
        stalled = sum((now - started).total_seconds() > 150 for started in in_flight.values())
        failed = sum(value.get("state") == "failed" for value in coverage.values())
        warnings = []
        if unknown:
            warnings.append(f"{unknown} contracts have no successful poll recorded")
        if age is not None and age > expected * 1.5 + 30:
            warnings.append("Some contracts are overdue for polling")
        if elapsed is not None and elapsed > expected * 1.5 + 30:
            warnings.append("The current full sweep is behind schedule")
        if stalled:
            warnings.append(f"{stalled} polling workers have stalled")
        if failed:
            warnings.append(f"{failed} contracts failed their latest poll")
        return {
            "oldest_contract": oldest,
            "oldest_success_at": oldest_time.isoformat() if oldest_time and oldest_time.year > 1 else None,
            "oldest_success_age_seconds": round(age, 1) if age is not None else None,
            "unpolled_contracts": unknown, "failed_contracts": failed,
            "requests_last_minute": sum(0 <= (now - value).total_seconds() < 60 for value in requests),
            "in_flight_requests": len(in_flight), "stalled_workers": stalled,
            "completed_sweeps": sweeps, "sweep_remaining_contracts": remaining,
            "last_sweep_seconds": round(sweep_seconds, 1) if sweep_seconds is not None else None,
            "current_sweep_elapsed_seconds": round(elapsed, 1) if elapsed is not None else None,
            "last_progress_at": progress.isoformat() if progress else None,
            "coverage_warning": "; ".join(warnings) or None,
            "full_tick_windows": sum(value.get("received_ticks", 0) >= 1200 for value in coverage.values()),
        }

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
            if key == "options":
                feed.update(rate_limit_per_minute=self._option_rate_limit, concurrent_workers=self._option_workers,
                            effective_cycle_seconds=max(60, count * 60 / self._option_rate_limit))
                feed.update(self._option_health(active_options))
                if feed["coverage_warning"] and feed["state"] == "healthy":
                    feed["state"] = "degraded"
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


class SlidingWindowLimiter:
    def __init__(self, limit, seconds, stop):
        self.limit, self.seconds, self.stop = limit, seconds, stop
        self._starts, self._lock, self._paused_until = deque(), Lock(), 0.0

    def try_acquire(self):
        with self._lock:
            now = time.monotonic()
            while self._starts and self._starts[0] <= now - self.seconds:
                self._starts.popleft()
            if self.stop.is_set() or now < self._paused_until or len(self._starts) >= self.limit:
                return False
            self._starts.append(now)
            return True

    def acquire(self):
        while not self.stop.is_set():
            with self._lock:
                now = time.monotonic()
                while self._starts and self._starts[0] <= now - self.seconds:
                    self._starts.popleft()
                wait_for = max(0, self._paused_until - now)
                if len(self._starts) >= self.limit:
                    wait_for = max(wait_for, self._starts[0] + self.seconds - now)
                if wait_for <= 0:
                    self._starts.append(now)
                    return True
            self.stop.wait(min(wait_for, .5))
        return False

    def pause(self, seconds):
        with self._lock:
            self._paused_until = max(self._paused_until, time.monotonic() + seconds)


def _timestamp(value):
    try:
        parsed = datetime.fromisoformat(value)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    except (TypeError, ValueError):
        return datetime.min.replace(tzinfo=UTC)


def open_interest_movers(contracts, snapshots, catalog, limit=5):
    """Rank positive and negative daily OI changes with snapshot-mid estimates."""
    contracts_by_id = {item["instrument_id"]: item for item in contracts}
    oi_by_instrument = {
        item["instrument"]: (item.get("open_interest_change"), item.get("latest_open_interest"))
        for item in catalog
    }
    movers = []
    for snapshot in snapshots:
        instrument = str(snapshot.get("symbol", "")).strip().upper()
        change, current_oi = oi_by_instrument.get(instrument, (None, None))
        if instrument not in contracts_by_id or change in (None, 0):
            continue
        try:
            bid, ask = Decimal(str(snapshot["bid"])), Decimal(str(snapshot["ask"]))
            change = int(change)
            current_oi = None if current_oi is None else int(current_oi)
        except (KeyError, InvalidOperation, TypeError, ValueError):
            continue
        if bid < 0 or ask <= 0 or bid > ask:
            continue
        midpoint = (bid + ask) / 2
        estimated_notional = Decimal(change) * midpoint * Decimal("100")
        contract = contracts_by_id[instrument]
        movers.append({"instrument": instrument, "underlying": contract["underlying"], "change": change,
                       "current_open_interest": current_oi,
                       "midpoint": midpoint, "estimated_notional": estimated_notional})
    positive = sorted((item for item in movers if item["change"] > 0), key=lambda item: item["estimated_notional"], reverse=True)[:limit]
    negative = sorted((item for item in movers if item["change"] < 0), key=lambda item: item["estimated_notional"])[:limit]
    return positive + negative


def expiration_open_interest_summary(catalog, underlying_prices):
    """Aggregate OI by expiration and calculate max pain from tracked strikes."""
    grouped = {}
    for item in catalog:
        try:
            underlying = str(item["underlying"]).upper()
            expiry = str(item["expiry"])
            right = str(item["right"]).upper()
            strike = Decimal(str(item["strike"]))
            open_interest = int(item["latest_open_interest"])
            change = item.get("open_interest_change")
            change = None if change is None else int(change)
        except (KeyError, InvalidOperation, TypeError, ValueError):
            continue
        if not underlying or not expiry or right not in {"CALL", "PUT"} or open_interest < 0:
            continue
        grouped.setdefault((underlying, expiry), []).append((right, strike, open_interest, change))
    rows = []
    for (underlying, expiry), contracts in sorted(grouped.items()):
        try:
            price = Decimal(str(underlying_prices[underlying]))
        except (KeyError, InvalidOperation, TypeError, ValueError):
            price = None
        call_itm = call_otm = put_itm = put_otm = 0
        call_change = put_change = 0
        call_change_known = put_change_known = False
        for right, strike, oi, change in contracts:
            if right == "CALL":
                if price is not None and strike < price: call_itm += oi
                else: call_otm += oi
                if change is not None:
                    call_change += change
                    call_change_known = True
            else:
                if price is not None and strike > price: put_itm += oi
                else: put_otm += oi
                if change is not None:
                    put_change += change
                    put_change_known = True
        strikes = sorted({strike for _, strike, _, _ in contracts})
        max_pain = min(strikes, key=lambda settlement: sum(oi * max(settlement - strike, Decimal(0)) if right == "CALL" else oi * max(strike - settlement, Decimal(0)) for right, strike, oi, _ in contracts))
        calls, puts = call_itm + call_otm, put_itm + put_otm
        ratio = None if calls == 0 else Decimal(puts) / Decimal(calls)
        price_vs_max_pain = None if price is None or max_pain == 0 else (price / max_pain - 1) * 100
        rows.append({"underlying": underlying, "expiry": expiry, "call_itm": call_itm, "call_otm": call_otm,
                     "call_oi_change": call_change if call_change_known else None,
                     "put_itm": put_itm, "put_otm": put_otm,
                     "put_oi_change": put_change if put_change_known else None, "max_pain": max_pain,
                     "put_call_ratio": ratio, "price_vs_max_pain": price_vs_max_pain})
    return rows


def render_open_interest_movers(sample_date, movers, expirations=(), coverage=None):
    estimate_note = escape_markdown("Estimated notional = OI change × current midpoint × 100")
    lines = [f"📊 *Open interest top movers — {escape_markdown(sample_date)}*", f"_{estimate_note}_"]
    if coverage is not None:
        sampled, tracked = coverage
        unavailable = tracked - sampled
        coverage_text = f"Coverage: {sampled:,} of {tracked:,} tracked contracts"
        if unavailable:
            coverage_text += f"; {unavailable:,} unavailable for this update"
        lines.append(f"_{escape_markdown(coverage_text)}_")
    if not movers:
        lines.append(escape_markdown("No comparable contracts with a valid current bid/ask."))
    else:
        rows = []
        for item in movers:
            option_type = "CALL" if re.search(r"C\d{8}$", item["instrument"]) else "PUT" if re.search(r"P\d{8}$", item["instrument"]) else "OPT"
            estimate = ("+" if item["estimated_notional"] > 0 else "-") + _money(abs(item["estimated_notional"]))
            midpoint = _money(item["midpoint"])
            description = _option_description(item["instrument"], item["underlying"])
            current_oi = "—" if item["current_open_interest"] is None else f"{item['current_open_interest']:,}"
            rows.append((f"{item['change']:+,}", current_oi, option_type, description, midpoint, estimate))
        lines.extend(("", code_table(
            (("ΔOI", "right"), ("Current OI", "right"), ("Type", "left"), ("Contract", "left"),
             ("Mid", "right"), ("Est. Notional", "right")), rows,
        )))
    for underlying in dict.fromkeys(item["underlying"] for item in expirations):
        lines.extend(("", f"📅 *{escape_markdown(underlying)} open interest by expiration*"))
        rows = []
        for item in (row for row in expirations if row["underlying"] == underlying):
            expiry = datetime.strptime(item["expiry"], "%Y-%m-%d").strftime("%b %d, %Y")
            ratio = "—" if item["put_call_ratio"] is None else f"{item['put_call_ratio']:.2f}"
            variance = "—" if item["price_vs_max_pain"] is None else f"{item['price_vs_max_pain']:+.1f}%"
            call_change = "—" if item["call_oi_change"] is None else f"{item['call_oi_change']:+,}"
            put_change = "—" if item["put_oi_change"] is None else f"{item['put_oi_change']:+,}"
            rows.append((expiry, f"{item['call_itm']:,}", f"{item['call_otm']:,}", call_change,
                         f"{item['put_itm']:,}", f"{item['put_otm']:,}", put_change,
                         f"{item['max_pain']:.2f}", ratio, variance))
        lines.append(code_table(
            (("Expiration", "left"), ("C ITM", "right"), ("C OTM", "right"), ("C ΔOI", "right"),
             ("P ITM", "right"), ("P OTM", "right"), ("P ΔOI", "right"), ("MaxPain", "right"),
             ("P/C", "right"), ("Px/MP", "right")), rows,
        ))
    return "\n".join(lines)


def render_open_interest_notifications(sample_date, movers, expirations, coverage=None, new_strikes=()):
    """Keep each MarkdownV2 message comfortably below Telegram's text limit."""
    messages = [render_open_interest_movers(sample_date, movers, coverage=coverage)]
    for underlying in dict.fromkeys(item["underlying"] for item in expirations):
        underlying_rows = [item for item in expirations if item["underlying"] == underlying]
        for page, start in enumerate(range(0, len(underlying_rows), 24), start=1):
            chunk = underlying_rows[start:start + 24]
            message = render_open_interest_movers(sample_date, [], chunk).split("\n\n", 1)[-1]
            if len(underlying_rows) > 24:
                lines = message.splitlines()
                lines[0] += f" _{escape_markdown(f'page {page}')}_"
                message = "\n".join(lines)
            if len(message) > 3900:
                raise ValueError("open-interest expiration table exceeded Telegram message size")
            messages.append(message)
    strike_rows = []
    for item in sorted(new_strikes, key=lambda row: (row.get("underlying") or "", row.get("expiry") or "", row.get("right") or "", Decimal(str(row.get("strike") or 0)))):
        try:
            expiry = datetime.strptime(item["expiry"], "%Y-%m-%d").strftime("%b %d, %Y")
            strike = f"${Decimal(str(item['strike'])):,.2f}"
        except (KeyError, InvalidOperation, TypeError, ValueError):
            continue
        strike_rows.append((item["underlying"], expiry, item["right"], strike))
    for page, start in enumerate(range(0, len(strike_rows), 60), start=1):
        title = "🆕 *New Strikes*"
        if len(strike_rows) > 60:
            title += f" _{escape_markdown(f'page {page}')}_"
        table = code_table(
            (("Underlying", "left"), ("Expiration", "left"), ("Type", "left"), ("Strike", "right")),
            strike_rows[start:start + 60],
        )
        message = f"{title}\n{table}"
        if len(message) > 3900:
            raise ValueError("new-strike table exceeded Telegram message size")
        messages.append(message)
    return tuple(messages)

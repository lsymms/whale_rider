"""Explicit lifecycle control for injected, read-only ingestion operations."""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from threading import Event, RLock, Thread
from typing import Any, Protocol, Sequence

from .ingestion import OptionContract


class IngestionOperations(Protocol):
    def consume_stock_batch(self, symbols: Sequence[str], max_messages: int) -> Any: ...
    def poll_options(self, contracts: Sequence[OptionContract]) -> Any: ...


@dataclass(frozen=True, slots=True)
class IngestionStatus:
    state: str
    stock_symbols: tuple[str, ...]
    option_contracts: tuple[str, ...]
    started_at: datetime | None
    stopped_at: datetime | None
    last_stock: dict[str, Any] | None
    last_options: dict[str, Any] | None
    stock_reconnects: int = 0
    last_failure: str | None = None
    stock_last_attempt_at: datetime | None = None
    stock_last_activity_at: datetime | None = None
    options_last_attempt_at: datetime | None = None
    options_last_activity_at: datetime | None = None

    def view(self) -> dict[str, Any]:
        result = asdict(self)
        for key in ("started_at", "stopped_at", "stock_last_attempt_at", "stock_last_activity_at", "options_last_attempt_at", "options_last_activity_at"):
            if result[key] is not None:
                result[key] = result[key].isoformat()
        return result


class IngestionLifecycle:
    """Explicit, read-only ingestion control with an optional supervised mode."""

    def __init__(self, operations: IngestionOperations | None = None, now: callable | None = None) -> None:
        self._operations, self._now = operations, now or (lambda: datetime.now(UTC))
        self._status = IngestionStatus("stopped", (), (), None, None, None, None)
        self._lock = RLock()
        self._stop_event = Event()
        self._threads: tuple[Thread, ...] = ()

    def status(self) -> IngestionStatus:
        with self._lock:
            return self._status

    def add_stock_symbol(self, symbol: str) -> IngestionStatus:
        """Add a stock to the read-only scope without interrupting its loops."""
        normalized = symbol.strip().upper()
        if not normalized:
            raise ValueError("ticker is required")
        with self._lock:
            if normalized in self._status.stock_symbols:
                return self._status
            self._status = replace(
                self._status,
                stock_symbols=(*self._status.stock_symbols, normalized),
            )
            return self._status

    @property
    def operations(self) -> IngestionOperations | None:
        """Read-only access for local reporting surfaces."""
        return self._operations

    def start(self, stock_symbols: Sequence[str], option_contracts: Sequence[OptionContract]) -> IngestionStatus:
        if self._operations is None:
            raise ValueError("ingestion operations are not configured")
        symbols = tuple(dict.fromkeys(symbol.strip().upper() for symbol in stock_symbols if symbol.strip()))
        if not symbols:
            raise ValueError("at least one stock symbol is required")
        ids = [contract.instrument_id for contract in option_contracts]
        if len(ids) != len(set(ids)):
            raise ValueError("option contract identifiers must be unique")
        with self._lock:
            if self._status.state == "running":
                raise ValueError("ingestion is already running")
            self._stop_event.clear()
            self._status = IngestionStatus("running", symbols, tuple(ids), self._now(), None, None, None)
            return self._status

    def start_continuously(self, stock_symbols: Sequence[str], option_contracts: Sequence[OptionContract], *, max_stock_messages: int = 25) -> IngestionStatus:
        """Start independent stock and option loops after explicit operator action.

        Stock reconnects never stall option polling; option quota pacing never
        blocks the stock stream.  The threads are daemon threads because this
        service is local, but ``stop`` always requests and joins them.
        """
        status = self.start(stock_symbols, option_contracts)
        stock = Thread(target=self._stock_loop, args=(max_stock_messages,), name="webull-stock-ingestion", daemon=True)
        options = Thread(target=self._option_loop, args=(tuple(option_contracts),), name="webull-option-ingestion", daemon=True)
        self._threads = (stock, options)
        stock.start()
        options.start()
        return status

    def stop(self) -> IngestionStatus:
        self._stop_event.set()
        # A receive call is bounded by the transport timeout; do not make an
        # HTTP response wait indefinitely for a misbehaving provider.
        for thread in self._threads:
            if thread.is_alive():
                thread.join(timeout=0.25)
        self._threads = ()
        with self._lock:
            self._status = IngestionStatus("stopped", self._status.stock_symbols, self._status.option_contracts, self._status.started_at, self._now(), self._status.last_stock, self._status.last_options, self._status.stock_reconnects, self._status.last_failure)
            return self._status

    def run_once(self, option_contracts: Sequence[OptionContract], *, max_stock_messages: int = 25) -> IngestionStatus:
        if self.status().state != "running":
            raise ValueError("ingestion is not running")
        assert self._operations is not None
        stock = self._operations.consume_stock_batch(self._status.stock_symbols, max_stock_messages)
        options = self._operations.poll_options(option_contracts)
        now = self._now()
        with self._lock:
            current = self._status
            self._status = IngestionStatus(
                "running", current.stock_symbols, current.option_contracts, current.started_at, None,
                asdict(stock), asdict(options), current.stock_reconnects, None,
                now, now if _has_activity(stock, "received_messages", "appended_events") else current.stock_last_activity_at,
                now, now if _has_activity(options, "received_ticks", "appended_events") else current.options_last_activity_at,
            )
            return self._status

    def _stock_loop(self, max_stock_messages: int) -> None:
        delay = 0.25
        while not self._stop_event.is_set() and self.status().state == "running":
            try:
                assert self._operations is not None
                result = self._operations.consume_stock_batch(self.status().stock_symbols, max_stock_messages)
                values = asdict(result)
                reconnect = bool(values.get("reconnect_required"))
                now = self._now()
                with self._lock:
                    current = self._status
                    self._status = IngestionStatus(
                        current.state, current.stock_symbols, current.option_contracts, current.started_at, current.stopped_at,
                        values, current.last_options, current.stock_reconnects + int(reconnect), None,
                        now, now if _has_activity(values, "received_messages", "appended_events") else current.stock_last_activity_at,
                        current.options_last_attempt_at, current.options_last_activity_at,
                    )
                if reconnect:
                    self._stop_event.wait(delay)
                    delay = min(delay * 2, 15)
                else:
                    delay = 0.25
                    # A successful bounded receive returns immediately for
                    # empty or replayed batches. Yield before the next cycle
                    # so this worker cannot monopolize the lifecycle lock and
                    # prevent an operator stop request from being served.
                    self._stop_event.wait(delay)
            except Exception as error:  # transport failures are visible, not fatal to options
                self._record_failure("stock", error)
                self._stop_event.wait(delay)
                delay = min(delay * 2, 15)

    def _option_loop(self, contracts: Sequence[OptionContract]) -> None:
        while not self._stop_event.is_set() and self.status().state == "running":
            try:
                assert self._operations is not None
                result = self._operations.poll_options(contracts)
                values = asdict(result)
                now = self._now()
                with self._lock:
                    current = self._status
                    self._status = IngestionStatus(
                        current.state, current.stock_symbols, current.option_contracts, current.started_at, current.stopped_at,
                        current.last_stock, values, current.stock_reconnects, None,
                        current.stock_last_attempt_at, current.stock_last_activity_at,
                        now, now if _has_activity(values, "received_ticks", "appended_events") else current.options_last_activity_at,
                    )
                wait = max(0.05, float(values.get("effective_cycle_seconds", 1)))
                self._stop_event.wait(wait)
            except Exception as error:
                self._record_failure("options", error)
                self._stop_event.wait(1)

    def _record_failure(self, source: str, error: Exception) -> None:
        with self._lock:
            current = self._status
            self._status = IngestionStatus(
                current.state, current.stock_symbols, current.option_contracts, current.started_at, current.stopped_at,
                current.last_stock, current.last_options, current.stock_reconnects, f"{source}: {type(error).__name__}",
                self._now() if source == "stock" else current.stock_last_attempt_at,
                current.stock_last_activity_at,
                self._now() if source == "options" else current.options_last_attempt_at,
                current.options_last_activity_at,
            )


def _has_activity(result: Any, *keys: str) -> bool:
    """Whether a completed cycle delivered provider data, including replays."""
    values = asdict(result) if not isinstance(result, dict) else result
    return any(bool(values.get(key)) for key in keys)

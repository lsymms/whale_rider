"""Bounded read-only option polling and stock stream orchestration."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Mapping, Sequence

from backend.adapters.webull.market import StockTickStream, normalize_webull_tick
from backend.domain.market import Journal, Provenance, SourceMode


@dataclass(frozen=True, slots=True)
class OptionContract:
    instrument_id: str
    underlying: str


@dataclass(frozen=True, slots=True)
class PollCoverage:
    requested_contracts: int
    polled_contracts: int
    skipped_contracts: int
    rate_limit_per_minute: int
    requested_cycle_seconds: float
    effective_cycle_seconds: float
    appended_events: int
    gaps_recorded: int
    received_ticks: int
    successful_contracts: int


class OptionTickScheduler:
    def __init__(self, fetch_ticks: Callable[[OptionContract], Sequence[Mapping[str, Any]]], journal: Journal, now: Callable[[], datetime], *, rate_limit_per_minute: int = 48, requested_cycle_seconds: float = 10) -> None:
        if rate_limit_per_minute < 1 or requested_cycle_seconds <= 0:
            raise ValueError("positive polling limits are required")
        self._fetch, self._journal, self._now = fetch_ticks, journal, now
        self._limit, self._requested, self._cursor = rate_limit_per_minute, requested_cycle_seconds, 0
        self._last_success: dict[str, datetime] = {}
        self._request_times: deque[datetime] = deque()

    def poll_cycle(self, contracts: Sequence[OptionContract]) -> PollCoverage:
        if not contracts:
            return PollCoverage(0, 0, 0, self._limit, self._requested, self._requested, 0, 0, 0, 0)
        cycle_start = self._now()
        while self._request_times and (cycle_start - self._request_times[0]).total_seconds() >= 60:
            self._request_times.popleft()
        effective = max(self._requested, 60 * len(contracts) / self._limit)
        # The interval quota makes rotation predictable; the rolling window is
        # the hard guard when a supervisor retries or is restarted quickly.
        interval_permitted = max(1, int(self._limit * self._requested // 60))
        permitted = min(interval_permitted, self._limit - len(self._request_times))
        count = min(len(contracts), permitted)
        selected = [contracts[(self._cursor + index) % len(contracts)] for index in range(count)]
        self._cursor = (self._cursor + count) % len(contracts)
        appended = gaps = received_ticks = successful_contracts = 0
        for contract in selected:
            # A cycle is one polling observation. Keeping a single timestamp
            # makes coverage accounting consistent across selected contracts.
            now = cycle_start
            self._request_times.append(now)
            try:
                ticks = self._fetch(contract)
            # Transports can expose quota and HTTP failures as different
            # exception types.  A single contract failure must not terminate
            # the bounded cycle or conceal the coverage gap.
            except (OSError, TimeoutError, ConnectionError):
                start = self._last_success.get(contract.instrument_id, now)
                if now > start:
                    self._journal.record_gap(instrument_id=contract.instrument_id, underlying=contract.underlying, asset_type="option", start=start, end=now, reason="option_poll_failed", provenance=Provenance("webull", SourceMode.POLLED, None, now, f"poll-failure:{contract.instrument_id}"))
                    gaps += 1
                continue
            successful_contracts += 1
            received_ticks += len(ticks)
            for tick in ticks:
                try:
                    event = normalize_webull_tick(tick, asset_type="option", received_at=now, source_mode=SourceMode.POLLED, instrument_id=contract.instrument_id, underlying=contract.underlying)
                except ValueError:
                    continue
                if self._journal.append(event)[0].value == "appended":
                    appended += 1
            self._last_success[contract.instrument_id] = now
        return PollCoverage(len(contracts), len(selected), len(contracts) - len(selected), self._limit, self._requested, effective, appended, gaps, received_ticks, successful_contracts)


class WebullOptionTickFetcher:
    """Minimal read-only adapter for the bounded option polling universe."""

    def __init__(self, client: Any) -> None:
        self._client = client

    def __call__(self, contract: OptionContract) -> Sequence[Mapping[str, Any]]:
        response = self._client.get_option_ticks(contract.instrument_id)
        if not 200 <= response.status < 300:
            raise OSError(f"Webull option ticks request failed with HTTP {response.status}")
        body = response.body
        if isinstance(body, list):
            return [item for item in body if isinstance(item, Mapping)]
        if not isinstance(body, Mapping):
            raise OSError("Webull option ticks response was not an object or list")
        for key in ("ticks", "items", "data"):
            values = body.get(key)
            if isinstance(values, list):
                return [item for item in values if isinstance(item, Mapping)]
            if isinstance(values, Mapping):
                nested = values.get("ticks", values.get("items", values.get("data")))
                if isinstance(nested, list):
                    return [item for item in nested if isinstance(item, Mapping)]
        return []


class IngestionWorker:
    def __init__(self, stock_stream: StockTickStream, option_scheduler: OptionTickScheduler) -> None:
        self.stock_stream, self.option_scheduler = stock_stream, option_scheduler

    @property
    def journal(self) -> Journal:
        """The shared, normalized read-only event journal for this worker."""
        return self.stock_stream._journal

    def consume_stock_batch(self, symbols: Sequence[str], max_messages: int):
        return self.stock_stream.consume(symbols, max_messages=max_messages)

    def poll_options(self, contracts: Sequence[OptionContract]) -> PollCoverage:
        return self.option_scheduler.poll_cycle(contracts)

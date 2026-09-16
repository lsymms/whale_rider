"""Redacted measurements for validating a selected live option polling scope."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from statistics import mean
from typing import Any, Callable, Mapping, Sequence

from backend.adapters.webull.market import normalize_webull_tick
from backend.domain.market import SourceMode
from backend.workers.ingestion import OptionContract


@dataclass(frozen=True, slots=True)
class OptionReadinessReport:
    requested_contracts: int
    sample_rounds: int
    attempted_requests: int
    successful_requests: int
    failed_requests: int
    received_ticks: int
    execution_shaped_ticks: int
    normalized_executions: int
    notional_ready_executions: int
    provider_timestamped_ticks: int
    identified_ticks: int
    reliably_identified_ticks: int
    mean_request_interval_seconds: float | None
    max_request_interval_seconds: float | None

    def redacted_dict(self) -> dict[str, object]:
        """Return counts and timings only: no payloads, credentials, or account data."""
        return asdict(self)


class OptionReadinessSampler:
    """Measure actual responses without treating quotes or malformed rows as trades."""

    def __init__(self, fetch_ticks: Callable[[OptionContract], Sequence[Mapping[str, Any]]], now: Callable[[], datetime]) -> None:
        self._fetch = fetch_ticks
        self._now = now

    def sample(self, contracts: Sequence[OptionContract], rounds: int) -> OptionReadinessReport:
        if not contracts:
            raise ValueError("at least one option contract is required")
        if rounds < 1:
            raise ValueError("sample rounds must be positive")
        attempted = succeeded = failed = received = execution_shaped = normalized = notional_ready = timestamped = identified = reliable = 0
        request_times: list[datetime] = []
        for _ in range(rounds):
            for contract in contracts:
                observed_at = self._now()
                request_times.append(observed_at)
                attempted += 1
                try:
                    ticks = self._fetch(contract)
                except (OSError, TimeoutError, ConnectionError):
                    failed += 1
                    continue
                succeeded += 1
                received += len(ticks)
                for tick in ticks:
                    event_type = str(tick.get("event_type", tick.get("type", "execution"))).lower()
                    if event_type not in {"execution", "trade"}:
                        continue
                    execution_shaped += 1
                    if tick.get("event_time") is not None or tick.get("timestamp") is not None or tick.get("time") is not None:
                        timestamped += 1
                    event_id = tick.get("execution_id") or tick.get("event_id") or tick.get("id")
                    if event_id:
                        identified += 1
                    if event_id and bool(tick.get("identity_reliable", False)):
                        reliable += 1
                    try:
                        event = normalize_webull_tick(tick, asset_type="option", received_at=observed_at, source_mode=SourceMode.POLLED, instrument_id=contract.instrument_id, underlying=contract.underlying)
                    except ValueError:
                        continue
                    normalized += 1
                    if event.notional is not None:
                        notional_ready += 1
        intervals = [(later - earlier).total_seconds() for earlier, later in zip(request_times, request_times[1:])]
        return OptionReadinessReport(
            len(contracts), rounds, attempted, succeeded, failed, received,
            execution_shaped, normalized, notional_ready, timestamped, identified,
            reliable, round(mean(intervals), 3) if intervals else None,
            round(max(intervals), 3) if intervals else None,
        )

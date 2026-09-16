from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest

from backend.workers.ingestion import OptionContract
from backend.workers.ingestion_lifecycle import IngestionLifecycle


@dataclass
class StockResult:
    appended_events: int = 2


@dataclass
class OptionResult:
    polled_contracts: int = 1
    received_ticks: int = 1


class FakeOperations:
    def __init__(self): self.calls = []
    def consume_stock_batch(self, symbols, max_messages): self.calls.append(("stock", tuple(symbols), max_messages)); return StockResult()
    def poll_options(self, contracts): self.calls.append(("options", tuple(item.instrument_id for item in contracts))); return OptionResult()


def test_lifecycle_has_no_startup_calls_and_stop_blocks_future_cycles():
    operations = FakeOperations()
    lifecycle = IngestionLifecycle(operations, now=lambda: datetime(2026, 9, 15, 14, 30, tzinfo=UTC))
    assert lifecycle.status().state == "stopped" and operations.calls == []
    started = lifecycle.start(["nvda", "NVDA"], [OptionContract("NVDA-C", "NVDA")])
    assert started.stock_symbols == ("NVDA",) and operations.calls == []
    running = lifecycle.run_once([OptionContract("NVDA-C", "NVDA")], max_stock_messages=5)
    assert running.last_stock == {"appended_events": 2} and operations.calls == [("stock", ("NVDA",), 5), ("options", ("NVDA-C",))]
    assert lifecycle.stop().state == "stopped"
    with pytest.raises(ValueError, match="not running"):
        lifecycle.run_once([])


def test_start_requires_explicit_injected_operations_and_valid_scope():
    with pytest.raises(ValueError, match="not configured"):
        IngestionLifecycle().start(["NVDA"], [])
    with pytest.raises(ValueError, match="at least one"):
        IngestionLifecycle(FakeOperations()).start([], [])


def test_add_stock_symbol_updates_the_scope_without_stopping_ingestion():
    lifecycle = IngestionLifecycle(FakeOperations())
    assert lifecycle.add_stock_symbol("nvda").stock_symbols == ("NVDA",)
    lifecycle.start(["NVDA"], [])
    status = lifecycle.add_stock_symbol("aapl")
    assert status.state == "running"
    assert status.stock_symbols == ("NVDA", "AAPL")
    assert lifecycle.add_stock_symbol("AAPL").stock_symbols == ("NVDA", "AAPL")


def test_lifecycle_status_separates_attempt_freshness_from_feed_activity():
    operations = FakeOperations()
    clock = iter((
        datetime(2026, 9, 15, 14, 30, tzinfo=UTC),
        datetime(2026, 9, 15, 14, 30, 1, tzinfo=UTC),
    ))
    lifecycle = IngestionLifecycle(operations, now=lambda: next(clock))
    lifecycle.start(["NVDA"], [])
    status = lifecycle.run_once([])
    assert status.stock_last_attempt_at == datetime(2026, 9, 15, 14, 30, 1, tzinfo=UTC)
    assert status.stock_last_activity_at == status.stock_last_attempt_at
    assert status.options_last_activity_at == status.options_last_attempt_at
    assert status.view()["stock_last_activity_at"].endswith("+00:00")
    with pytest.raises(ValueError, match="already running"):
        lifecycle.start(["NVDA"], [])

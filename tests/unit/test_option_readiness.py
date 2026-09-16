from datetime import datetime, timedelta, timezone

from backend.workers.ingestion import OptionContract
from backend.workers.option_readiness import OptionReadinessSampler


NOW = datetime(2026, 9, 16, 14, 30, tzinfo=timezone.utc)


def tick(**changes):
    value = {"event_type": "execution", "execution_id": "trade-1", "identity_reliable": True, "event_time": NOW.isoformat(), "quantity": "3", "price": "2.50", "multiplier": "100"}
    value.update(changes)
    return value


def test_readiness_report_measures_quality_without_retaining_raw_ticks():
    clock = iter((NOW, NOW + timedelta(seconds=2), NOW + timedelta(seconds=5), NOW + timedelta(seconds=9)))
    sampler = OptionReadinessSampler(lambda _: [tick(), {"type": "quote"}, tick(execution_id=None, multiplier=None)], lambda: next(clock))
    report = sampler.sample([OptionContract("NVDA-C", "NVDA")], 4)
    assert report.attempted_requests == report.successful_requests == 4
    assert report.received_ticks == 12 and report.execution_shaped_ticks == report.normalized_executions == 8
    assert report.notional_ready_executions == 4
    assert report.provider_timestamped_ticks == 8 and report.identified_ticks == report.reliably_identified_ticks == 4
    assert report.mean_request_interval_seconds == 3 and report.max_request_interval_seconds == 4
    assert "ticks" not in report.redacted_dict()


def test_readiness_report_counts_transport_failures_and_requires_scope():
    sampler = OptionReadinessSampler(lambda _: (_ for _ in ()).throw(OSError("unavailable")), lambda: NOW)
    report = sampler.sample([OptionContract("NVDA-C", "NVDA")], 1)
    assert report.failed_requests == 1 and report.received_ticks == 0
    try:
        sampler.sample([], 1)
    except ValueError as error:
        assert str(error) == "at least one option contract is required"
    else:
        raise AssertionError("empty scope must be rejected")

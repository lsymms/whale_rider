from datetime import datetime, timedelta, timezone
from pathlib import Path

from backend.adapters.telegram import TelegramAdapter
from backend.domain.market import Journal, Provenance, SourceMode, normalize_execution
from backend.domain.notifications import DeliveryState
from backend.storage import Database, RuleStore, SqliteOutbox
from backend.workers.alert_evaluation import PersistentAlertWorker, _new_york_time, render_test_alert
from backend.workers.delivery import DeliveryWorker


NOW = datetime(2026, 9, 15, 14, 30, tzinfo=timezone.utc)


def database(tmp_path: Path) -> Database:
    value = Database(tmp_path / "runtime" / "whale-rider.sqlite3")
    value.migrate()
    return value


def stock_event(event_id: str = "trade-1"):
    return normalize_execution(
        {"instrument_id": "NVDA", "underlying": "NVDA", "asset_type": "stock", "event_time": NOW.isoformat(), "quantity": "10000", "quantity_unit": "shares", "price": "100", "side": "B"},
        Provenance("fixture", SourceMode.REPLAY, NOW, NOW, "hash-" + event_id, event_id, True),
    )


def rule() -> dict[str, object]:
    return {"template": "A01", "asset_type": "stock", "universe": ["NVDA"], "minimum_quantity": "10000", "minimum_notional": "1000000", "cooldown_seconds": 60, "destination_id": "test-chat", "expires_after_seconds": 120}


def test_option_alert_includes_contract_ticker_and_underlying(tmp_path: Path) -> None:
    db = database(tmp_path)
    retrieved = NOW + timedelta(seconds=61, milliseconds=234)
    option_rule = {**rule(), "asset_type": "option", "universe": ["GME"], "minimum_quantity": "5", "minimum_notional": "1", "notification_color": "red"}
    RuleStore(db).create("gme-option", option_rule)
    event = normalize_execution(
        {"instrument_id": "GME261002C00005000", "underlying": "GME", "asset_type": "option", "event_time": NOW.isoformat(), "quantity": "5", "price": "10", "price_multiplier": "100", "side": "S"},
        Provenance("fixture", SourceMode.REPLAY, retrieved, retrieved, "option-hash", "option-trade-1", True),
    )

    result = PersistentAlertWorker(RuleStore(db), SqliteOutbox(db)).process_event(event, now=retrieved)

    assert result[0].notification is not None
    assert "🔴 *gme\\-option*" in result[0].notification.text
    assert "_Single trade threshold · Options · GME · volume ≥ 5 · notional ≥ $1\\.00_" in result[0].notification.text
    assert "*Ticker:* GME $5 Call expiring 10/02/2026" in result[0].notification.text
    assert "*Side:* 🔴 Sell" in result[0].notification.text
    assert "*Volume × price:* 5 × $10\\.00" in result[0].notification.text
    assert "*💰 Notional: $5,000\\.00*" in result[0].notification.text
    assert "*Observed:* 09/15/2026 10:30:00\\.000 AM EDT" in result[0].notification.text
    assert "*Retrieved:* 09/15/2026 10:31:01\\.234 AM EDT" in result[0].notification.text
    assert "*Observed\\-to\\-retrieved delay:* 1m 1\\.234s" in result[0].notification.text
    fields = result[0].notification.text.splitlines()[3:10]
    assert [line.split(":", 1)[0] for line in fields] == ["*Ticker", "*💰 Notional", "*Volume × price", "*Side", "*Observed", "*Retrieved", "*Observed\\-to\\-retrieved delay"]


def test_persisted_active_rule_enqueues_once_and_cooldown_prevents_second_delivery(tmp_path: Path) -> None:
    db = database(tmp_path)
    RuleStore(db).create("large-nvda", rule())
    outbox = SqliteOutbox(db)
    worker = PersistentAlertWorker(RuleStore(db), outbox)
    journal = Journal()
    _, appended = journal.append(stock_event())
    first = worker.process_replay(journal, now=NOW)
    assert first[0].notification is not None and first[0].notification.state is DeliveryState.PENDING
    assert "🔵 *large\\-nvda*" in first[0].notification.text
    assert "*Ticker:* NVDA" in first[0].notification.text
    assert "*Side:* 🟢 Buy" in first[0].notification.text
    assert "*Volume × price:* 10,000 × $100\\.00" in first[0].notification.text
    assert "*💰 Notional: $1,000,000\\.00*" in first[0].notification.text
    second = worker.process_event(appended, now=NOW + timedelta(seconds=1))
    assert second[0].notification is None and second[0].outcome is not None and second[0].outcome.code.value == "duplicate"
    restarted = PersistentAlertWorker(RuleStore(db), outbox)
    replayed_after_restart = restarted.process_event(appended, now=NOW + timedelta(seconds=2))
    assert replayed_after_restart[0].notification is not None
    assert replayed_after_restart[0].notification.notification_id == first[0].notification.notification_id
    assert outbox.lease_next(NOW) is not None
    assert outbox.lease_next(NOW) is None


def test_new_york_observed_time_uses_est_and_edt() -> None:
    winter = _new_york_time(datetime(2026, 1, 15, 15, 0, tzinfo=timezone.utc))
    summer = _new_york_time(datetime(2026, 7, 15, 15, 0, tzinfo=timezone.utc))
    assert (winter.hour, winter.tzname()) == (10, "EST")
    assert (summer.hour, summer.tzname()) == (11, "EDT")


def test_unknown_provider_side_is_rendered_as_neutral(tmp_path: Path) -> None:
    db = database(tmp_path)
    RuleStore(db).create("neutral-nvda", rule())
    event = normalize_execution(
        {"instrument_id": "NVDA", "underlying": "NVDA", "asset_type": "stock", "event_time": NOW.isoformat(), "quantity": "10000", "price": "100", "side": "G"},
        Provenance("fixture", SourceMode.REPLAY, NOW, NOW, "neutral-hash", "neutral-trade", True),
    )

    result = PersistentAlertWorker(RuleStore(db), SqliteOutbox(db)).process_event(event, now=NOW)

    assert result[0].notification is not None
    assert "*Side:* ⚪ Neutral" in result[0].notification.text


def test_delivery_test_uses_the_alert_notification_format() -> None:
    text = render_test_alert(NOW)
    assert text.splitlines()[:4] == [
        "🔵 *Whale Rider notification test*",
        "_Test notification · Options · GME · volume ≥ 10,000 · notional ≥ $250,000\\.00_",
        "",
        "*Ticker:* GME $25 Call expiring 10/09/2026",
    ]
    assert "*Side:* 🟢 Buy" in text
    assert "*💰 Notional: $250,000\\.00*" in text
    assert "*Observed\\-to\\-retrieved delay:* 1\\.234s" in text
    fields = text.splitlines()[3:10]
    assert [line.split(":", 1)[0] for line in fields] == ["*Ticker", "*💰 Notional", "*Volume × price", "*Side", "*Observed", "*Retrieved", "*Observed\\-to\\-retrieved delay"]


def test_offline_fake_telegram_delivery_retries_then_sends(tmp_path: Path) -> None:
    db = database(tmp_path)
    RuleStore(db).create("large-nvda", rule())
    outbox = SqliteOutbox(db)
    worker = PersistentAlertWorker(RuleStore(db), outbox)
    journal = Journal()
    _, event = journal.append(stock_event())
    worker.process_event(event, now=NOW)
    attempts: list[str] = []

    def transport(destination: str, text: str) -> str:
        attempts.append(destination)
        if len(attempts) == 1:
            raise OSError("offline")
        return "fake-message-1"

    adapter = TelegramAdapter(transport, test_destination_id="test-chat", test_delivery_enabled=True, live_delivery_enabled=True)
    delivery = DeliveryWorker(outbox, adapter)  # type: ignore[arg-type]
    retry = delivery.deliver_one(NOW)
    assert retry is not None and retry.state is DeliveryState.RETRY_WAIT
    sent = delivery.deliver_one(NOW + timedelta(seconds=60))
    assert sent is not None and sent.state is DeliveryState.SENT and sent.external_message_id == "fake-message-1"
    assert attempts == ["test-chat", "test-chat"]


def test_gap_and_paused_rules_never_enqueue(tmp_path: Path) -> None:
    db = database(tmp_path)
    store = RuleStore(db)
    store.create("large-nvda", rule())
    store.pause("large-nvda")
    outbox = SqliteOutbox(db)
    worker = PersistentAlertWorker(store, outbox)
    journal = Journal()
    gap = journal.record_gap(instrument_id="NVDA", underlying="NVDA", asset_type="stock", start=NOW, end=NOW + timedelta(seconds=2), reason="fixture_gap", provenance=Provenance("fixture", SourceMode.REPLAY, NOW, NOW, "gap"))
    assert worker.process_event(gap, now=NOW)[0].skipped_reason == "gap_not_evaluable"
    _, event = journal.append(stock_event())
    paused = worker.process_event(event, now=NOW)
    assert paused[0].skipped_reason == "rule_inactive"
    assert outbox.lease_next(NOW) is None


def test_trade_details_survive_webull_normalization_and_follow_existing_fields(tmp_path: Path) -> None:
    from backend.adapters.webull.market import normalize_webull_tick
    from backend.workers.telegram_markdown import escape_markdown

    for asset, instrument in (("stock", "NVDA"), ("option", "NVDA261002C00100000")):
        db = database(tmp_path / asset)
        RuleStore(db).create("details", {**rule(), "asset_type": asset, "minimum_notional": "1"})
        event = normalize_webull_tick(
            {"symbol": "NVDA", "time": NOW.isoformat(), "volume": "10000", "price": "100",
             "multiplier": "100", "bid": "99.995", "ask": "100.005", "bid_size": 0,
             "ask_size": 12, "condition": ["A", "B"], "exchange": "X_[Q]",
             "sequence": 123, "extra": {"flag": True}},
            asset_type=asset, received_at=NOW, source_mode=SourceMode.POLLED,
            instrument_id=instrument,
        )
        result = PersistentAlertWorker(RuleStore(db), SqliteOutbox(db)).process_event(event, now=NOW)
        text = result[0].notification.text
        assert text.index("*Bid:*") > text.index("retrieved delay:*")
        for expected in ("*Bid:* 99.995", "*Ask:* 100.005", "*Bid size:* 0",
                         '*Conditions:* ["A", "B"]', "*Exchange:* X_[Q]",
                         '*Extra:* {"flag": true}', "*Sequence:* 123"):
            label, value = expected.split(":* ", 1)
            assert label + ":* " + escape_markdown(value) in text
        assert f"*Instrument:* {instrument}" in text
        assert "*Source:* webull" in text


def test_missing_trade_details_are_explicit(tmp_path: Path) -> None:
    db = database(tmp_path)
    RuleStore(db).create("details", rule())
    result = PersistentAlertWorker(RuleStore(db), SqliteOutbox(db)).process_event(stock_event(), now=NOW)
    text = result[0].notification.text
    for label in ("Bid", "Ask", "Conditions", "Exchange"):
        assert f"*{label}:* Unavailable" in text

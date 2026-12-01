"""Offline bridge from normalized journal records to persistent alerts and outbox items."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import os
import re
from uuid import NAMESPACE_URL, uuid5
from typing import Callable

from backend.domain.alerts import AlertEngine, AlertOutcome, AlertRule, MarketEvent, RuleTemplate
from backend.domain.market import EventKind, Journal, NormalizedMarketEvent
from backend.domain.notifications import DeliveryKind, Notification
from backend.storage import RuleStore, SqliteOutbox
from backend.storage.alerts import StoredRule
from backend.workers.telegram_markdown import alert_color_marker, escape_markdown


@dataclass(frozen=True, slots=True)
class EvaluationResult:
    rule_id: str
    event_offset: int | None
    outcome: AlertOutcome | None
    notification: Notification | None
    skipped_reason: str | None = None


class PersistentAlertWorker:
    """Evaluate active rules, with optional quote enrichment only for triggered alerts."""

    def __init__(self, rules: RuleStore, outbox: SqliteOutbox, engine: AlertEngine | None = None, *, enrich_event: Callable[[NormalizedMarketEvent], NormalizedMarketEvent] | None = None) -> None:
        self._rules = rules
        self._outbox = outbox
        self._engine = engine or AlertEngine()
        self._enrich_event = enrich_event

    def process_replay(self, journal: Journal, *, after_offset: int = 0, now: datetime) -> tuple[EvaluationResult, ...]:
        return tuple(result for event in journal.replay(after_offset=after_offset) for result in self.process_event(event, now=now))

    def process_event(self, event: NormalizedMarketEvent, *, now: datetime) -> tuple[EvaluationResult, ...]:
        if event.kind is not EventKind.EXECUTION:
            return (EvaluationResult("", event.offset, None, None, skipped_reason=f"{event.kind.value}_not_evaluable"),)
        results: list[EvaluationResult] = []
        notification_event = None
        for stored in self._rules.list():
            if stored.state != "active" or (stored.paused_until is not None and stored.paused_until > now):
                results.append(EvaluationResult(stored.rule_id, event.offset, None, None, "rule_inactive"))
                continue
            try:
                rule, destination, expiry = build_rule(stored)
            except (KeyError, ValueError, ArithmeticError) as error:
                results.append(EvaluationResult(stored.rule_id, event.offset, None, None, f"invalid_rule:{error}"))
                continue
            outcome = self._engine.evaluate(rule, to_alert_event(event))
            # A04 only enriches the primary alert's evidence; creating a second
            # delivery here would violate the catalog's no-duplicate requirement.
            if not outcome.triggered or outcome.enrichment_only:
                results.append(EvaluationResult(stored.rule_id, event.offset, outcome, None))
                continue
            if notification_event is None:
                notification_event = event
                if self._enrich_event is not None:
                    try:
                        notification_event = self._enrich_event(event)
                    except Exception:
                        # A quote outage must never suppress an otherwise valid trade alert.
                        notification_event = replace(event, trade_details=event.trade_details + (("quote_lookup", "Unavailable (lookup failed)"),))
            event_identity = event.provenance.provider_event_id or event.offset or event.provenance.payload_hash
            idempotency = f"alert:{stored.rule_id}:{stored.revision}:{event.provenance.source}:{event_identity}"
            notification = Notification(
                notification_id=str(uuid5(NAMESPACE_URL, idempotency)),
                idempotency_key=idempotency,
                kind=DeliveryKind.ALERT,
                destination_id=destination,
                text=render_alert(stored, notification_event, outcome),
                created_at=now,
                expires_at=now + expiry,
            )
            results.append(EvaluationResult(stored.rule_id, event.offset, outcome, self._outbox.enqueue(notification)))
        return tuple(results)


def build_rule(stored: StoredRule) -> tuple[AlertRule, str, timedelta]:
    value = stored.payload
    alert_color_marker(value.get("notification_color", "blue"))
    rule = AlertRule(
        rule_id=stored.rule_id,
        template=RuleTemplate(str(value["template"])),
        asset_type=str(value["asset_type"]),
        universe=frozenset(str(item) for item in value.get("universe", [])),
        minimum_quantity=Decimal(str(value["minimum_quantity"])),
        minimum_notional=Decimal(str(value["minimum_notional"])),
        qualifying_minimum_notional=Decimal(str(value["qualifying_minimum_notional"])) if value.get("qualifying_minimum_notional") is not None else None,
        cooldown=timedelta(seconds=int(value.get("cooldown_seconds", 60))),
        rolling_window=timedelta(seconds=int(value.get("rolling_window_seconds", 60))),
        repeated_count=int(value.get("repeated_count", 3)),
        held_underlyings=frozenset(str(item) for item in value.get("held_underlyings", [])),
        escalation_multiple=Decimal(str(value.get("escalation_multiple", "2"))),
    )
    destination = str(value["destination_id"]).strip()
    if destination == "local":
        destination = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not destination:
        raise ValueError("destination_id is required")
    expiry = timedelta(seconds=int(value.get("expires_after_seconds", 60)))
    if expiry <= timedelta(0):
        raise ValueError("expires_after_seconds must be positive")
    return rule, destination, expiry


def to_alert_event(event: NormalizedMarketEvent) -> MarketEvent:
    assert event.quantity is not None and event.price is not None
    event_id = event.provenance.provider_event_id or f"{event.provenance.source}:{event.provenance.payload_hash}:{event.offset}"
    return MarketEvent(
        event_id=event_id,
        instrument_id=event.instrument_id,
        underlying=event.underlying,
        asset_type=event.asset_type,
        event_type="execution",
        event_time=event.event_time,
        quantity=event.quantity,
        price=event.price,
        price_multiplier=event.price_multiplier,
        # A normalized multiplier is an explicit contract field, never a guessed 100.
        multiplier_verified=event.asset_type == "stock" or event.price_multiplier is not None,
        identity_reliable=event.provenance.identity_reliable,
    )


def render_alert(stored: StoredRule, event: NormalizedMarketEvent, outcome: AlertOutcome) -> str:
    quantity = _plain_number(event.quantity or Decimal("0"))
    price = _money(event.price or Decimal("0"))
    notional = _money(outcome.notional or Decimal("0"))
    observed = _new_york_time(event.event_time)
    retrieved = _new_york_time(event.provenance.received_at)
    observed_text = _timestamp(observed)
    retrieved_text = _timestamp(retrieved)
    ticker = event.underlying if event.asset_type == "stock" else _option_description(event.instrument_id, event.underlying)
    marker = alert_color_marker(stored.payload.get("notification_color", "blue"))
    lines = [
        f"{marker} *{escape_markdown(stored.rule_id)}*",
        f"_{escape_markdown(_rule_details(stored))}_",
        "",
        f"*Ticker:* {escape_markdown(ticker)}",
        f"*💰 Notional: {escape_markdown(notional)}*",
        f"*Volume × price:* {escape_markdown(f'{quantity} × {price}')}",
    ]
    if stored.payload.get("template") == "A01":
        side_marker = "🟢" if event.side == "Buy" else "🔴" if event.side == "Sell" else "⚪"
        lines.append(f"*Side:* {side_marker} {event.side}")
    lines.extend((
        f"*Observed:* {escape_markdown(observed_text)}",
        f"*Retrieved:* {escape_markdown(retrieved_text)}",
        f"*Observed\-to\-retrieved delay:* {escape_markdown(_duration(event.provenance.received_at - event.event_time))}",
    ))
    lines.extend(_trade_details(event))
    return "\n".join(lines)



def _trade_details(event: NormalizedMarketEvent) -> list[str]:
    """Append explicit provider values without inferring quotes or condition meanings."""
    details = dict(event.trade_details)
    fields = [
        ("Instrument", event.instrument_id),
        ("Quantity unit", event.quantity_unit or "Unavailable"),
        ("Multiplier", _plain_number(event.price_multiplier) if event.price_multiplier is not None else "Unavailable"),
    ]
    consumed = set()
    for label, aliases in (
        ("Bid", ("bid", "bid_price", "bidPrice")),
        ("Ask", ("ask", "ask_price", "askPrice")),
        ("Bid size", ("bid_size", "bidSize")),
        ("Ask size", ("ask_size", "askSize")),
        ("Conditions", ("conditions", "condition", "trade_conditions", "tradeConditions")),
        ("Exchange", ("exchange", "exchange_code", "exchangeCode")),
    ):
        present = [key for key in aliases if details.get(key) not in (None, "")]
        snapshot_key = {"Bid": "snapshot_bid", "Ask": "snapshot_ask", "Bid size": "snapshot_bid_size", "Ask size": "snapshot_ask_size"}.get(label)
        if present:
            fields.append((label, "; ".join(details[key] for key in present)))
        elif snapshot_key and snapshot_key in details:
            value = details[snapshot_key]
            if label in {"Bid", "Ask"}:
                value = "$" + value
            fields.append((f"{label} (current quote)", value))
        else:
            fields.append((label, "Unavailable"))
        consumed.update(present)
    if any(key.startswith("snapshot_") for key in details):
        fields.append(("Quote context", "Current market quote, not the quote at execution"))
        if "snapshot_source" in details:
            fields.append(("Quote source", details["snapshot_source"]))
        consumed.update(key for key in details if key.startswith("snapshot_"))
    # These aliases already appear in the existing trade summary.
    consumed.update({"symbol", "timestamp", "time", "size", "volume", "multiplier", "type", "event_type"})
    fields.extend((key.replace("_", " ").capitalize(), value) for key, value in details.items() if key not in consumed)
    fields.append(("Source", f"{event.provenance.source} ({event.provenance.source_mode.value})"))
    return [f"*{escape_markdown(label)}:* {escape_markdown(value)}" for label, value in fields]


def _option_description(instrument_id: str, underlying: str) -> str:
    match = re.fullmatch(r".+?(\d{6})([CP])(\d{8})", instrument_id)
    if match is None:
        return f"{underlying} option"
    expiry = datetime.strptime(match.group(1), "%y%m%d")
    option_type = "Call" if match.group(2) == "C" else "Put"
    strike = Decimal(match.group(3)) / Decimal("1000")
    strike_text = format(strike.normalize(), "f")
    return f"{underlying} ${strike_text} {option_type} expiring {expiry.strftime('%m/%d/%Y')}"


def _rule_details(stored: StoredRule) -> str:
    value = stored.payload
    template = "Single trade threshold" if value.get("template") == "A01" else "1-minute aggregate" if value.get("template") == "A03" else str(value.get("template", "Rule"))
    asset = "Options" if value.get("asset_type") == "option" else "Stocks"
    universe = ", ".join(str(item) for item in value.get("universe", [])) or "all watched instruments"
    details = f"{template} · {asset} · {universe} · volume ≥ {_plain_number(Decimal(str(value['minimum_quantity'])))} · notional ≥ {_money(Decimal(str(value['minimum_notional'])))}"
    if value.get("template") == "A03":
        details += f" · {value.get('rolling_window_seconds', 60)}s window"
    return details


def _money(value: Decimal) -> str:
    return f"${value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):,.2f}"


def _plain_number(value: Decimal) -> str:
    return f"{value.normalize():,f}"


def _timestamp(value: datetime) -> str:
    return f"{value.strftime('%m/%d/%Y %I:%M:%S.%f')[:-3]} {value.strftime('%p')} {value.tzname()}"


def _duration(value: timedelta) -> str:
    milliseconds = round(value.total_seconds() * 1000)
    sign = "-" if milliseconds < 0 else ""
    minutes, remainder = divmod(abs(milliseconds), 60_000)
    seconds = remainder / 1000
    return f"{sign}{minutes}m {seconds:.3f}s" if minutes else f"{sign}{seconds:.3f}s"


def render_test_alert(retrieved_at: datetime) -> str:
    """Build a delivery test that exercises the production alert layout."""
    retrieved = _new_york_time(retrieved_at)
    observed = _new_york_time(retrieved_at - timedelta(seconds=1, milliseconds=234))
    return "\n".join((
        "🔵 *Whale Rider notification test*",
        f"_{escape_markdown('Test notification · Options · GME · volume ≥ 10,000 · notional ≥ $250,000.00')}_",
        "",
        f"*Ticker:* {escape_markdown('GME $25 Call expiring 10/09/2026')}",
        f"*💰 Notional: {escape_markdown('$250,000.00')}*",
        f"*Volume × price:* {escape_markdown('10,000 × $25.00')}",
        "*Side:* 🟢 Buy",
        f"*Observed:* {escape_markdown(_timestamp(observed))}",
        f"*Retrieved:* {escape_markdown(_timestamp(retrieved))}",
        f"*Observed\-to\-retrieved delay:* {escape_markdown(_duration(retrieved_at - (retrieved_at - timedelta(seconds=1, milliseconds=234))))}",
        "*Instrument:* GME261009C00025000",
        "*Quantity unit:* contracts",
        "*Multiplier:* 100",
        f"*Bid:* {escape_markdown('24.95')}",
        f"*Ask:* {escape_markdown('25.05')}",
        "*Bid size:* 100",
        "*Ask size:* 200",
        "*Conditions:* Unavailable",
        "*Exchange:* Unavailable",
        f"*Source:* {escape_markdown('delivery test (sample data)')}",
    ))


def _new_york_time(value: datetime) -> datetime:
    """Convert UTC to US Eastern using the post-2007 federal DST rules."""
    utc = value.astimezone(UTC)
    second_sunday = 8 + (6 - datetime(utc.year, 3, 8).weekday()) % 7
    first_sunday = 1 + (6 - datetime(utc.year, 11, 1).weekday()) % 7
    daylight_start = datetime(utc.year, 3, second_sunday, 7, tzinfo=UTC)
    daylight_end = datetime(utc.year, 11, first_sunday, 6, tzinfo=UTC)
    eastern = timezone(timedelta(hours=-4), "EDT") if daylight_start <= utc < daylight_end else timezone(timedelta(hours=-5), "EST")
    return utc.astimezone(eastern)

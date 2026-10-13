"""HTTP routes for local fakes and deterministic domain operations."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
import json
import os
import urllib.parse
import urllib.request

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from backend.storage.trade_query import TradeQuery
from backend.storage.monitor import MonitorStore

from backend.domain.alerts.engine import AlertEngine, AlertRule, MarketEvent, RuleTemplate
from backend.domain.positions import VersionConflict
from backend.storage import RuleConflict, RuleNotFound, RuleStore, SqliteOutbox
from backend.workers.alert_evaluation import render_test_alert
from backend.workers.telegram_markdown import alert_color_marker

from .service import LocalApiService, decimal_text, parse_datetime, required_text, utc_now


router = APIRouter(prefix="/api/v1")

@router.get("/notifications/settings")
async def notification_settings(request: Request) -> dict[str, object]:
    return dict(request.app.state.notification_state)

@router.put("/notifications/settings")
async def update_notification_settings(payload: dict[str, object], request: Request) -> dict[str, object]:
    current = request.app.state.notification_state
    enabled = payload.get("enabled", current["enabled"])
    movers = payload.get("oi_top_movers", current["oi_top_movers"])
    if not isinstance(enabled, bool):
        raise HTTPException(status_code=422, detail={"code": "validation_error", "message": "enabled must be a boolean"})
    if not isinstance(movers, int) or isinstance(movers, bool) or not 1 <= movers <= 10:
        raise HTTPException(status_code=422, detail={"code": "validation_error", "message": "oi_top_movers must be an integer from 1 to 10"})
    value = MonitorStore(request.app.state.database).save_notification_settings(enabled, movers)
    request.app.state.notification_state.update(value)
    return value

@router.post("/notifications/test")
async def test_notification() -> dict[str, object]:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        raise HTTPException(status_code=503, detail={"code": "telegram_not_configured", "message": "Telegram bot token and chat ID are not configured."})
    body = urllib.parse.urlencode({"chat_id": chat_id, "text": render_test_alert(utc_now()), "parse_mode": "MarkdownV2"}).encode()
    request = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=body, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception as error:
        raise HTTPException(status_code=502, detail={"code": "telegram_delivery_failed", "message": str(error)}) from error
    if not payload.get("ok"):
        raise HTTPException(status_code=502, detail={"code": "telegram_delivery_failed", "message": "Telegram rejected the test message."})
    return {"delivered": True, "message_id": payload.get("result", {}).get("message_id")}

@router.get("/notifications/history")
async def notification_history(request: Request) -> list[dict[str, object]]:
    items = SqliteOutbox(request.app.state.database).history()
    return [{"notification_id": item.notification_id, "kind": item.kind.value, "destination_id": item.destination_id, "text": item.text, "created_at": item.created_at.isoformat(), "state": item.state.value, "attempts": item.attempts, "external_message_id": item.external_message_id, "last_error": item.last_error} for item in items]


def service(request: Request) -> LocalApiService:
    return request.app.state.local_api


def failure(error: Exception) -> HTTPException:
    return HTTPException(status_code=422, detail={"code": "validation_error", "message": str(error)})


def rules(request: Request) -> RuleStore:
    return RuleStore(request.app.state.database)


def rule_view(value: object) -> dict[str, object]:
    return {"rule_id": value.rule_id, "revision": value.revision, "state": value.state, "paused_until": value.paused_until.isoformat() if value.paused_until else None, "rule": dict(value.payload)}


@router.get("/rules")
async def list_rules(request: Request) -> list[dict[str, object]]:
    return [rule_view(value) for value in rules(request).list()]


@router.post("/rules", status_code=201)
async def create_rule(payload: dict[str, object], request: Request) -> dict[str, object]:
    try:
        rule_id = required_text(payload, "rule_id")
        alert_color_marker(payload.get("notification_color", "blue"))
        return rule_view(rules(request).create(rule_id, payload))
    except (ValueError, RuleConflict) as error:
        raise failure(error) from error


@router.patch("/rules/{rule_id}")
async def revise_rule(rule_id: str, payload: dict[str, object], request: Request) -> dict[str, object]:
    try:
        match = request.headers.get("if-match")
        if match is None:
            raise ValueError("If-Match revision header is required")
        alert_color_marker(payload.get("notification_color", "blue"))
        return rule_view(rules(request).revise(rule_id, int(match), payload))
    except RuleNotFound as error:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "rule not found"}) from error
    except (ValueError, RuleConflict) as error:
        status = 409 if isinstance(error, RuleConflict) else 422
        raise HTTPException(status_code=status, detail={"code": "revision_conflict" if status == 409 else "validation_error", "message": str(error)}) from error


@router.post("/rules/{rule_id}/pause")
async def pause_rule(rule_id: str, payload: dict[str, object], request: Request) -> dict[str, object]:
    try:
        until = parse_datetime(payload["until"], utc_now()) if payload.get("until") is not None else None
        return rule_view(rules(request).pause(rule_id, until))
    except RuleNotFound as error:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "rule not found"}) from error
    except (ValueError, RuleConflict) as error:
        raise failure(error) from error


@router.post("/rules/{rule_id}/archive")
async def archive_rule(rule_id: str, request: Request) -> dict[str, object]:
    try:
        return rule_view(rules(request).archive(rule_id))
    except RuleNotFound as error:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "rule not found"}) from error


@router.get("/capabilities")
async def capabilities(request: Request) -> dict[str, object]:
    return service(request).capabilities()


@router.post("/capabilities/probe")
async def probe_capabilities(request: Request) -> dict[str, object]:
    """Explicit read-only operator action; never invoked by startup or GET status."""
    try:
        return service(request).refresh_capabilities()
    except ValueError as error:
        raise failure(error) from error

@router.post("/rules/{rule_id}/resume")
async def resume_rule(rule_id: str, request: Request) -> dict[str, object]:
    try:
        return rule_view(rules(request).resume(rule_id))
    except RuleNotFound as error:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "rule not found"}) from error
    except RuleConflict as error:
        raise failure(error) from error

@router.delete("/rules/{rule_id}", status_code=204)
async def delete_rule(rule_id: str, request: Request) -> None:
    try:
        rules(request).delete(rule_id)
    except RuleNotFound as error:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "rule not found"}) from error


@router.get("/ingestion/status")
async def ingestion_status(request: Request) -> dict[str, object]:
    return service(request).ingestion_status()


@router.get("/settings/watchlist")
def watch_settings(request: Request):
    return service(request).watch_settings()


@router.put("/settings/watchlist")
def save_watch_settings(payload: dict[str, object], request: Request):
    try:
        return service(request).save_watch_settings(payload)
    except ValueError as error:
        raise failure(error) from error


@router.get("/market/coverage")
def market_coverage(request: Request):
    return service(request)._monitor_store.coverage()


@router.get("/market/open-interest/options")
def open_interest_options(request: Request):
    monitor = service(request)._monitor
    contracts = monitor.resolved_options() if monitor else service(request).watch_settings().get("option_contracts", [])
    return {
        "options": service(request)._monitor_store.open_interest_options(item["instrument_id"] for item in contracts),
        "contracts": service(request)._monitor_store.open_interest_catalog(contracts),
    }


@router.get("/market/open-interest/history")
def open_interest_history(instrument: str, request: Request):
    monitor = service(request)._monitor
    contracts = monitor.resolved_options() if monitor else service(request).watch_settings().get("option_contracts", [])
    watched = {item["instrument_id"] for item in contracts}
    symbol = instrument.strip().upper()
    if symbol not in watched:
        raise HTTPException(status_code=422, detail={"code": "validation_error", "message": "instrument must be a tracked option"})
    return {"instrument": symbol, "history": service(request)._monitor_store.open_interest_history(symbol)}


@router.post("/market/open-interest/collect")
def collect_open_interest(payload: dict[str, object], request: Request):
    monitor = service(request)._monitor
    if monitor is None or monitor.client is None:
        raise HTTPException(status_code=503, detail={"code": "monitor_unavailable", "message": "market monitor is unavailable"})
    raw = payload.get("sample_date")
    try:
        sample_date = date.fromisoformat(str(raw))
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail={"code": "validation_error", "message": "sample_date must use YYYY-MM-DD"}) from None
    if sample_date > date.today():
        raise HTTPException(status_code=422, detail={"code": "validation_error", "message": "sample_date cannot be in the future"})
    return monitor.collect_open_interest(sample_date.isoformat())


@router.post("/ingestion/start")
async def start_ingestion(payload: dict[str, object], request: Request) -> dict[str, object]:
    try:
        symbols = payload.get("stock_symbols", [])
        contracts = payload.get("option_contracts", [])
        if not isinstance(symbols, list) or not all(isinstance(item, str) for item in symbols) or not isinstance(contracts, list) or not all(isinstance(item, dict) for item in contracts):
            raise ValueError("stock_symbols and option_contracts must be lists")
        return service(request).start_ingestion(symbols, contracts)
    except ValueError as error:
        raise failure(error) from error


@router.post("/ingestion/stop")
async def stop_ingestion(request: Request) -> dict[str, object]:
    return service(request).stop_ingestion()


def trade_query(
    ticker: str | None = None, asset_type: str | None = None, instrument: str | None = None,
    min_size: str | None = None, max_size: str | None = None,
    min_notional: str | None = None, max_notional: str | None = None,
    observed_from: str | None = None, observed_to: str | None = None,
    sort_by: str = "notional", sort_order: str = "desc",
    page: int = 1, page_size: int = 20, limit: int | None = None,
) -> TradeQuery:
    try:
        return TradeQuery(ticker, asset_type, instrument, min_size, max_size, min_notional, max_notional,
                          observed_from, observed_to, sort_by, sort_order, page, limit if limit is not None else page_size)
    except ValueError as error:
        raise failure(error) from error


@router.get("/market/biggest-trades")
def biggest_trades(request: Request, query: TradeQuery = Depends(trade_query)) -> dict[str, object]:
    try:
        return service(request).query_trades(query)
    except ValueError as error:
        raise failure(error) from error


@router.get("/market/trades.csv")
def download_trades(request: Request, query: TradeQuery = Depends(trade_query)):
    try:
        content = service(request).export_trades(query)
    except ValueError as error:
        raise failure(error) from error
    return StreamingResponse(content, media_type="text/csv", headers={
        "Content-Disposition": 'attachment; filename="watched-trades.csv"',
        "Cache-Control": "no-store",
    })


@router.post("/market/biggest-trades/watchlist")
async def add_biggest_trades_watch_ticker(payload: dict[str, object], request: Request) -> dict[str, object]:
    try:
        include_chain = payload.get("include_option_chain", False)
        if not isinstance(include_chain, bool):
            raise ValueError("include_option_chain must be boolean")
        return service(request).add_watched_ticker(required_text(payload, "ticker"), include_chain)
    except ValueError as error:
        raise failure(error) from error


@router.get("/option-contracts")
def option_contracts(underlying: str, request: Request, expiry: str | None = None) -> dict[str, object]:
    """Explicit, read-only option-chain selection; no order endpoint is reachable."""
    try:
        return service(request).option_contracts(underlying, expiry)
    except ValueError as error:
        raise failure(error) from error

@router.get("/instruments/search")
def instrument_search(request: Request, q: str = "") -> dict[str, object]:
    try: return service(request).search_instrument_catalog(q)
    except ValueError as error: raise failure(error) from error

@router.post("/instruments/refresh")
def instrument_refresh(request: Request) -> dict[str, object]:
    try: return service(request).refresh_instrument_catalog()
    except ValueError as error: raise failure(error) from error


@router.get("/option-expirations")
def option_expirations(underlying: str, request: Request) -> dict[str, object]:
    """List available expiration dates without sending the contract rows to the browser."""
    try:
        return service(request).option_expirations(underlying)
    except ValueError as error:
        raise failure(error) from error


@router.post("/rules/simulate")
async def simulate_rule(payload: dict[str, object]) -> dict[str, object]:
    try:
        raw_rule = payload["rule"]
        raw_event = payload["event"]
        if not isinstance(raw_rule, dict) or not isinstance(raw_event, dict):
            raise ValueError("rule and event must be objects")
        rule = AlertRule(
            rule_id=required_text(raw_rule, "rule_id"), template=RuleTemplate(required_text(raw_rule, "template")),
            asset_type=required_text(raw_rule, "asset_type"), universe=frozenset(str(value) for value in raw_rule.get("universe", [])),
            minimum_quantity=Decimal(required_text(raw_rule, "minimum_quantity")), minimum_notional=Decimal(required_text(raw_rule, "minimum_notional")),
            qualifying_minimum_notional=Decimal(str(raw_rule["qualifying_minimum_notional"])) if raw_rule.get("qualifying_minimum_notional") is not None else None,
            cooldown=timedelta(seconds=int(raw_rule.get("cooldown_seconds", 60))),
            held_underlyings=frozenset(str(value) for value in raw_rule.get("held_underlyings", [])),
        )
        event = MarketEvent(
            event_id=required_text(raw_event, "event_id"), instrument_id=required_text(raw_event, "instrument_id"), underlying=required_text(raw_event, "underlying"),
            asset_type=required_text(raw_event, "asset_type"), event_type=required_text(raw_event, "event_type"),
            event_time=parse_datetime(raw_event.get("event_time"), utc_now()), quantity=Decimal(required_text(raw_event, "quantity")), price=Decimal(required_text(raw_event, "price")),
            price_multiplier=Decimal(str(raw_event["price_multiplier"])) if raw_event.get("price_multiplier") is not None else None,
            multiplier_verified=bool(raw_event.get("multiplier_verified", False)), identity_reliable=bool(raw_event.get("identity_reliable", False)),
        )
        outcome = AlertEngine().evaluate(rule, event)
        return {"mode": "dry_run", "code": outcome.code.value, "triggered": outcome.triggered, "notional": decimal_text(outcome.notional), "enrichment_only": outcome.enrichment_only}
    except (KeyError, ValueError, ArithmeticError) as error:
        raise failure(error) from error


@router.post("/imports", status_code=202)
async def create_import(payload: dict[str, object], request: Request) -> dict[str, object]:
    try:
        draft = service(request).create_draft(payload)
        return draft_view(draft)
    except (ValueError, ArithmeticError) as error:
        raise failure(error) from error


@router.patch("/imports/{import_id}/rows")
async def review_import(import_id: str, payload: dict[str, object], request: Request) -> dict[str, object]:
    try:
        return draft_view(service(request).update_draft(import_id, payload))
    except KeyError as error:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "import draft not found"}) from error
    except (ValueError, ArithmeticError) as error:
        raise failure(error) from error


@router.post("/imports/{import_id}/commit")
async def commit_import(import_id: str, request: Request) -> dict[str, object]:
    try:
        return snapshot_view(service(request).commit_draft(import_id))
    except KeyError as error:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "import draft not found"}) from error
    except VersionConflict as error:
        raise HTTPException(status_code=409, detail={"code": "version_conflict", "message": str(error)}) from error
    except (ValueError, ArithmeticError) as error:
        raise failure(error) from error


@router.get("/positions/{account_id}")
async def positions(account_id: str, request: Request) -> dict[str, object]:
    try:
        return snapshot_view(service(request).current_snapshot(account_id))
    except KeyError as error:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "position snapshot not found"}) from error


@router.get("/positions/{account_id}/exposure")
async def exposure(account_id: str, request: Request) -> dict[str, object]:
    try:
        return service(request).exposure(account_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "position snapshot not found"}) from error


@router.post("/suggestions")
async def suggestions(payload: dict[str, object], request: Request) -> dict[str, object]:
    try:
        return service(request).suggestions(required_text(payload, "account_id"))
    except KeyError as error:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "position snapshot not found"}) from error
    except ValueError as error:
        raise failure(error) from error


def draft_view(draft: object) -> dict[str, object]:
    return {
        "import_id": draft.import_id, "account_id": draft.account_id, "expected_position_version": draft.expected_version,
        "status": "review_required" if draft.review_required else "ready_for_commit", "row_count": len(draft.rows),
    }


def snapshot_view(snapshot: object) -> dict[str, object]:
    return {
        "account_id": snapshot.account_id, "version": snapshot.version, "source": snapshot.source.value, "complete": snapshot.complete,
        "positions": [
            {"instrument_id": item.instrument_id, "underlying": item.underlying, "asset_type": item.asset_type, "quantity": decimal_text(item.quantity)}
            for item in snapshot.positions
        ],
    }

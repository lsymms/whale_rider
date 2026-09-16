from datetime import datetime, timezone

from backend.api.service import LocalApiService
from backend.domain.market import Journal, Provenance, SourceMode, normalize_execution
from backend.workers.ingestion_lifecycle import IngestionLifecycle


NOW = datetime(2026, 9, 16, 14, 30, tzinfo=timezone.utc)


def event(instrument: str, underlying: str, asset_type: str, quantity: str, price: str, multiplier: str | None = None):
    payload = {"instrument_id": instrument, "underlying": underlying, "asset_type": asset_type, "event_time": NOW.isoformat(), "quantity": quantity, "price": price}
    if multiplier is not None:
        payload["price_multiplier"] = multiplier
    return normalize_execution(payload, Provenance("test", SourceMode.REPLAY, NOW, NOW, instrument, instrument, True))


def test_biggest_trades_ranks_calculable_selected_scope_only():
    journal = Journal()
    journal.append(event("NVDA", "NVDA", "stock", "100", "10"))
    journal.append(event("NVDA-C", "NVDA", "option", "2", "4", "100"))
    journal.append(event("NVDA-NO-MULT", "NVDA", "option", "99", "9"))
    journal.append(event("AAPL", "AAPL", "stock", "999", "9"))
    lifecycle = IngestionLifecycle()
    lifecycle.add_stock_symbol("NVDA")
    service = LocalApiService(ingestion=lifecycle, journal=journal)
    result = service.biggest_trades()
    assert [(row["instrument"], row["notional"]) for row in result["trades"]] == [("NVDA", "1000"), ("NVDA-C", "800")]
    assert service.biggest_trades(asset_type="option")["trades"] == [result["trades"][1]]

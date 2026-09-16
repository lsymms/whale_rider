from datetime import datetime, timezone
from decimal import Decimal

from backend.adapters.webull.live import sdk_tick_to_execution


class Basic:
    def get_symbol(self): return "NVDA"
    def get_instrument_id(self): return "913256135"
    def get_timestamp(self): return 0


class Tick:
    def get_basic(self): return Basic()
    def get_time(self): return 1_789_741_800_000
    def get_price(self): return Decimal("175.25")
    def get_volume(self): return 100


def test_sdk_tick_becomes_an_unidentified_execution_mapping():
    result = sdk_tick_to_execution(Tick())
    assert result == {
        "event_type": "execution", "symbol": "NVDA", "instrument_id": "913256135",
        "event_time": 1_789_741_800_000, "quantity": 100, "price": Decimal("175.25"),
        "identity_reliable": False,
    }


def test_sdk_non_tick_is_excluded_and_mapping_is_retained():
    assert sdk_tick_to_execution(object()) is None
    raw = {"event_type": "execution"}
    assert sdk_tick_to_execution(raw) is raw

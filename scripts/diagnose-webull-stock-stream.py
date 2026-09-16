"""Report aggregate SDK-to-domain parsing results without printing market payloads."""
from __future__ import annotations

import argparse
import json
import threading
import time
from collections import Counter
from datetime import UTC, datetime
from typing import Any

from backend.adapters.webull.live import sdk_tick_to_execution
from backend.adapters.webull.market import normalize_webull_tick
from backend.adapters.webull.probe import WebullCredentials
from backend.domain.market import SourceMode


def inspect(value: Any, stats: Counter[str]) -> None:
    """Count parsing stages; raw values and provider error text never leave memory."""
    stats["received_values"] += 1
    stats[f"sdk_type:{type(value).__name__}"] += 1
    execution = sdk_tick_to_execution(value)
    if execution is None:
        stats["conversion_rejected"] += 1
        return
    stats["converted_executions"] += 1
    try:
        normalize_webull_tick(execution, asset_type="stock", received_at=datetime.now(UTC), source_mode=SourceMode.LIVE)
    except (TypeError, ValueError) as error:
        # Normalizer messages identify the invalid schema field, not a raw
        # provider value; exposing this bounded reason makes mapping repairable.
        reason = str(error)
        stats[f"normalization_rejected:{reason if len(reason) <= 80 else type(error).__name__}"] += 1
        return
    stats["normalized_executions"] += 1


def tick_view(value: Any) -> dict[str, object] | None:
    """A bounded operator view of the SDK-decoded trade fields, not its raw payload."""
    if not all(callable(getattr(value, name, None)) for name in ("get_basic", "get_price", "get_volume", "get_time")):
        return None
    basic = value.get_basic()
    return {
        "symbol": getattr(basic, "get_symbol", lambda: None)(),
        "instrument_id": getattr(basic, "get_instrument_id", lambda: None)(),
        "time": value.get_time(), "price": str(value.get_price()), "volume": value.get_volume(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Measure Webull SDK stock-tick parsing without exposing payloads.")
    parser.add_argument("--symbol", action="append", default=["NVDA"], help="Ticker to subscribe (repeatable)")
    parser.add_argument("--seconds", type=int, default=30)
    parser.add_argument("--show-ticks", action="store_true", help="Include at most 20 decoded tick field sets for the operator.")
    args = parser.parse_args()
    if args.seconds < 1:
        parser.error("seconds must be positive")
    from webull.data.common.category import Category
    from webull.data.common.subscribe_type import SubscribeType
    from webull.data.data_streaming_client import DataStreamingClient

    credentials = WebullCredentials.from_local_env()
    host = "data-api.webull.com" if credentials.host == "api.webull.com" else "data-api.sandbox.webull.com"
    stats: Counter[str] = Counter()
    ticks: list[dict[str, object]] = []
    client = DataStreamingClient(credentials.app_key, credentials.app_secret, "us", "whale-rider-parser-diagnostic", http_host=credentials.host, mqtt_host=host)

    def connected(stream: Any, _api: Any, _session: Any) -> None:
        stats["connected"] += 1
        stream.subscribe(args.symbol, Category.US_STOCK.name, [SubscribeType.TICK.name])
        stats["subscription_requested"] += 1

    def received(_stream: Any, _topic: str, values: Any) -> None:
        stats["callbacks"] += 1
        for value in values if isinstance(values, list) else [values]:
            inspect(value, stats)
            if args.show_ticks and len(ticks) < 20:
                view = tick_view(value)
                if view is not None:
                    ticks.append(view)

    client.on_connect_success = connected
    client.on_quotes_message = received
    thread = threading.Thread(target=client.connect_and_loop_forever, daemon=True)
    thread.start()
    time.sleep(args.seconds)
    client.disconnect()
    result: dict[str, object] = {"stats": dict(sorted(stats.items()))}
    if args.show_ticks:
        result["ticks"] = ticks
    print(json.dumps(result, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

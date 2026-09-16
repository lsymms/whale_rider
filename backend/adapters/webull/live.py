"""Read-only production composition for Webull's SDK streaming and HTTP ticks."""
from __future__ import annotations

from collections import deque
from datetime import UTC, datetime
from threading import Condition
from typing import Any, Mapping, Sequence

from backend.adapters.webull.market import StockStreamSession, StreamDisconnected, StockTickStream
from backend.adapters.webull.probe import WebullClient, WebullCredentials
from backend.domain.market import Journal
from backend.workers.ingestion import IngestionWorker, OptionTickScheduler, WebullOptionTickFetcher


def sdk_tick_to_execution(value: Any) -> Mapping[str, Any] | None:
    """Convert the SDK's tick object only; quotes/snapshots are never trades."""
    if isinstance(value, Mapping):
        return value
    required = ("get_basic", "get_price", "get_volume", "get_time")
    if not all(callable(getattr(value, name, None)) for name in required):
        return None
    basic = value.get_basic()
    symbol = getattr(basic, "get_symbol", lambda: "")()
    instrument_id = getattr(basic, "get_instrument_id", lambda: "")() or symbol
    # TickResult.time is a display-only HH:MM:SS value. Basic.timestamp is
    # the full epoch-millisecond event time required by the domain event.
    timestamp = getattr(basic, "timestamp", None) or value.get_time()
    if not symbol or not instrument_id or timestamp is None or value.get_price() is None or value.get_volume() is None:
        return None
    return {
        "event_type": "execution", "symbol": symbol, "instrument_id": instrument_id,
        "event_time": timestamp, "quantity": value.get_volume(), "price": value.get_price(),
        # The SDK tick schema has no documented execution identifier; retain
        # every observation instead of falsely deduplicating it.
        "identity_reliable": False,
    }


class SdkStockSession(StockStreamSession):
    """Adapt the official blocking MQTT SDK to the bounded stream contract."""

    def __init__(self, credentials: WebullCredentials, symbols: Sequence[str]) -> None:
        try:
            from webull.data.common.category import Category
            from webull.data.common.subscribe_type import SubscribeType
            from webull.data.data_streaming_client import DataStreamingClient
        except ImportError as error:  # surfaced in ingestion status, never silently downgraded
            raise StreamDisconnected("webull-openapi-python-sdk is not installed") from error
        self._messages: deque[Mapping[str, Any]] = deque()
        self._condition = Condition()
        self._closed = False
        mqtt_host = "data-api.webull.com" if credentials.host == "api.webull.com" else "data-api.sandbox.webull.com"
        self._client = DataStreamingClient(credentials.app_key, credentials.app_secret, "us", "whale-rider", http_host=credentials.host, mqtt_host=mqtt_host)

        def on_connect(client: Any, _api_client: Any, _session_id: Any) -> None:
            client.subscribe(list(symbols), Category.US_STOCK.name, [SubscribeType.TICK.name])

        def on_message(_client: Any, _topic: str, quotes: Any) -> None:
            values = quotes if isinstance(quotes, list) else [quotes]
            events = [event for item in values if (event := sdk_tick_to_execution(item)) is not None]
            with self._condition:
                self._messages.append({"events": events})
                self._condition.notify()

        self._client.on_connect_success = on_connect
        self._client.on_quotes_message = on_message
        # The SDK owns reconnect/resubscribe while this adapter provides a
        # bounded consumer. It starts only after the operator presses Start.
        import threading
        self._thread = threading.Thread(target=self._client.connect_and_loop_forever, name="webull-mqtt", daemon=True)
        self._thread.start()

    def receive(self, timeout_seconds: float) -> Mapping[str, Any] | None:
        with self._condition:
            if not self._messages and not self._closed:
                self._condition.wait(timeout_seconds)
            if self._closed:
                raise StreamDisconnected("stream closed")
            return self._messages.popleft() if self._messages else None

    def heartbeat(self) -> bool:
        return not self._closed

    def close(self) -> None:
        self._closed = True
        with self._condition:
            self._condition.notify_all()
        disconnect = getattr(self._client, "disconnect", None)
        if callable(disconnect):
            disconnect()


def build_live_operations(credentials: WebullCredentials | None = None) -> IngestionWorker:
    """Build only read-only data operations; credentials are never returned or logged."""
    configured = credentials or WebullCredentials.from_local_env()
    journal = Journal()
    client = WebullClient(configured)
    return IngestionWorker(
        StockTickStream(lambda symbols: SdkStockSession(configured, symbols), journal, lambda: datetime.now(UTC)),
        OptionTickScheduler(WebullOptionTickFetcher(client), journal, lambda: datetime.now(UTC)),
    )

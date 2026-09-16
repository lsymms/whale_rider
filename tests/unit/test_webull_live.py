from backend.adapters.webull.live import SdkStockSession, _streaming_token_from_local_env
from backend.adapters.webull.probe import WebullConfigurationError, WebullCredentials


def test_streaming_token_is_required(monkeypatch):
    monkeypatch.delenv("WEBULL_SDK_STREAMING_TOKEN", raising=False)
    try:
        _streaming_token_from_local_env()
    except WebullConfigurationError as error:
        assert "WEBULL_SDK_STREAMING_TOKEN" in str(error)
    else:
        raise AssertionError("missing stream token must be rejected")


def test_sdk_session_bypasses_sdk_token_creation_and_uses_env_token(monkeypatch):
    class FakeClient:
        def __init__(self, *_args, **_kwargs):
            self.api_client = type("ApiClient", (), {"token": None, "set_token": lambda api, value: setattr(api, "token", value)})()
            self.on_connect_success = None
            self.on_quotes_message = None

        def connect_and_loop_forever(self):
            self._init_client()

        def disconnect(self):
            pass

    session = SdkStockSession(
        WebullCredentials("production", "key", "secret", "rest-token"),
        "approved-stream-token",
        ["NVDA"],
        client_factory=FakeClient,
    )
    session._thread.join(timeout=1)
    assert session._client.api_client.token == "approved-stream-token"

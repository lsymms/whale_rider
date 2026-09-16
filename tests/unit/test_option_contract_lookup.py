from datetime import UTC, datetime

from backend.adapters.webull.contracts import WebullOptionContractLookup
from backend.adapters.webull.probe import HttpRequest, HttpResponse, WebullClient, WebullCredentials


def credentials() -> WebullCredentials:
    return WebullCredentials("production", "app-key", "app-secret", "secret-token")


def test_lookup_uses_read_only_v3_contract_endpoint_and_returns_safe_exact_ids() -> None:
    requests: list[HttpRequest] = []
    body = {"data": {"items": [
        {"option_symbol": "NVDA260918C00150000", "underlying_symbol": "NVDA", "expiration_date": "2026-09-18", "option_type": "CALL", "strike_price": "150"},
        {"option_symbol": "<script>", "underlying_symbol": "NVDA"},
    ]}}
    client = WebullClient(credentials(), transport=lambda request: requests.append(request) or HttpResponse(200, body), now=lambda: datetime(2026, 9, 16, tzinfo=UTC), nonce=lambda: "a" * 32)

    choices = WebullOptionContractLookup(client).list("nvda")

    assert [choice.as_dict() for choice in choices] == [{"instrument_id": "NVDA260918C00150000", "underlying": "NVDA", "expiry": "2026-09-18", "right": "CALL", "strike": "150"}]
    assert requests[0].path == "/trading/instruments/options/contracts/list?category=US_OPTION&underlying_symbols=NVDA&status=LISTING"
    assert requests[0].headers["x-version"] == "v3"


def test_lookup_returns_no_provider_error_text() -> None:
    client = WebullClient(credentials(), transport=lambda _: HttpResponse(417, {"message": "private provider details"}))
    try:
        WebullOptionContractLookup(client).list("NVDA")
    except ValueError as error:
        assert str(error) == "Webull option-chain lookup failed with HTTP 417"
    else:
        raise AssertionError("lookup should reject provider failures")


def test_lookup_preserves_every_provider_returned_contract() -> None:
    items = [{"option_symbol": f"NVDA260918C{strike:08d}", "underlying_symbol": "NVDA"} for strike in range(501)]
    client = WebullClient(credentials(), transport=lambda _: HttpResponse(200, {"data": {"items": items}}))
    assert len(WebullOptionContractLookup(client).list("NVDA")) == 501

from backend.adapters.webull.contracts import OptionContractChoice
from backend.api.service import LocalApiService


class Lookup:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def list(self, underlying: str) -> tuple[OptionContractChoice, ...]:
        self.calls.append(underlying)
        return (
            OptionContractChoice("NVDA260918C00150000", "NVDA", "2026-09-18", "CALL", "150"),
            OptionContractChoice("NVDA261016P00140000", "NVDA", "2026-10-16", "PUT", "140"),
        )


def test_expirations_are_returned_without_contract_rows_and_expiry_rows_use_cached_inventory() -> None:
    lookup = Lookup()
    service = LocalApiService(contract_lookup=lookup)  # type: ignore[arg-type]

    assert service.option_expirations("nvda") == {"underlying": "NVDA", "expirations": ["2026-09-18", "2026-10-16"]}
    assert service.option_contracts("NVDA", "2026-09-18")["contracts"] == [{"instrument_id": "NVDA260918C00150000", "underlying": "NVDA", "expiry": "2026-09-18", "right": "CALL", "strike": "150"}]
    assert lookup.calls == ["NVDA"]

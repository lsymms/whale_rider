"""Validated filters shared by paged trade reads and CSV exports."""
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
import math


@dataclass(frozen=True)
class TradeQuery:
    ticker: str | None = None
    asset_type: str | None = None
    instrument: str | None = None
    min_size: str | None = None
    max_size: str | None = None
    min_notional: str | None = None
    max_notional: str | None = None
    observed_from: str | None = None
    observed_to: str | None = None
    sort_by: str = "notional"
    sort_order: str = "desc"
    page: int = 1
    page_size: int = 20

    def __post_init__(self):
        if self.asset_type not in (None, "stock", "option"):
            raise ValueError("asset_type must be stock or option")
        if self.sort_by not in ("notional", "size", "observed_at", "price") or self.sort_order not in ("asc", "desc"):
            raise ValueError("invalid trade sort field or direction")
        if not 1 <= self.page <= 1_000_000 or not 1 <= self.page_size <= 100:
            raise ValueError("page must be 1-1000000 and page_size must be 1-100")
        for name in ("ticker", "instrument"):
            value = getattr(self, name)
            if value is not None:
                if not value.strip() or len(value) > 100:
                    raise ValueError(f"invalid {name}")
                object.__setattr__(self, name, value.strip().upper())
        for name in ("min_size", "max_size", "min_notional", "max_notional"):
            value = getattr(self, name)
            if value is not None:
                try:
                    number = Decimal(value)
                    valid = number.is_finite() and number >= 0 and math.isfinite(float(number))
                except (InvalidOperation, ValueError, OverflowError):
                    valid = False
                if not valid:
                    raise ValueError(f"{name} must be a finite nonnegative number")
        for low, high in (("min_size", "max_size"), ("min_notional", "max_notional")):
            if getattr(self, low) is not None and getattr(self, high) is not None and Decimal(getattr(self, low)) > Decimal(getattr(self, high)):
                raise ValueError(f"{low} must not exceed {high}")
        for name in ("observed_from", "observed_to"):
            value = getattr(self, name)
            if value is not None:
                try:
                    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                    if parsed.tzinfo is None:
                        raise ValueError()
                    object.__setattr__(self, name, parsed.astimezone(UTC).isoformat())
                except ValueError:
                    raise ValueError(f"{name} must be an ISO timestamp with timezone") from None
        if self.observed_from and self.observed_to and self.observed_from > self.observed_to:
            raise ValueError("observed_from must not exceed observed_to")

    def sql(self):
        clauses, values = [], []
        for field, name, operator in (
            ("t.underlying", "ticker", "="), ("t.asset_type", "asset_type", "="),
            ("t.instrument", "instrument", "="),
            ("CAST(json_extract(t.record_json,'$.quantity') AS REAL)", "min_size", ">="),
            ("CAST(json_extract(t.record_json,'$.quantity') AS REAL)", "max_size", "<="),
            ("t.notional", "min_notional", ">="), ("t.notional", "max_notional", "<="),
            ("t.event_time", "observed_from", ">="), ("t.event_time", "observed_to", "<="),
        ):
            value = getattr(self, name)
            if value is not None:
                clauses.append(f"{field} {operator} ?")
                values.append(float(value) if name.startswith(("min_", "max_")) else value)
        field = {"notional": "t.notional", "size": "CAST(json_extract(t.record_json,'$.quantity') AS REAL)",
                 "observed_at": "t.event_time", "price": "CAST(json_extract(t.record_json,'$.price') AS REAL)"}[self.sort_by]
        order = f"{field} {self.sort_order}, t.event_time {self.sort_order}, t.id {self.sort_order}"
        return clauses, values, order

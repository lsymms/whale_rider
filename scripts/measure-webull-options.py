"""Run a bounded, read-only option-feed readiness measurement.

This deliberately accepts only exact, operator-selected contract IDs. Its JSON
output contains aggregate counts and timings, never provider payloads or secrets.
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import UTC, datetime
from statistics import mean

from backend.adapters.webull.probe import WebullClient, WebullCredentials
from backend.workers.ingestion import OptionContract, WebullOptionTickFetcher
from backend.workers.option_readiness import OptionReadinessSampler


def parse_contract(value: str) -> OptionContract:
    try:
        instrument_id, underlying = value.split(":", 1)
    except ValueError as error:
        raise argparse.ArgumentTypeError("contracts must use INSTRUMENT_ID:UNDERLYING") from error
    instrument_id, underlying = instrument_id.strip(), underlying.strip().upper()
    if not instrument_id or not underlying:
        raise argparse.ArgumentTypeError("contracts must use INSTRUMENT_ID:UNDERLYING")
    return OptionContract(instrument_id, underlying)


def main() -> int:
    parser = argparse.ArgumentParser(description="Measure selected Webull option tick readiness without placing orders.")
    parser.add_argument("--contract", action="append", type=parse_contract, required=True, help="Exact provider contract ID and underlying, e.g. NVDA260918C00150000:NVDA")
    parser.add_argument("--rounds", type=int, default=3, help="Sequential observations of each selected contract (default: 3)")
    parser.add_argument("--pause-seconds", type=float, default=10, help="Delay between rounds (default: 10)")
    args = parser.parse_args()
    if args.rounds < 1 or args.pause_seconds < 0:
        parser.error("rounds must be positive and pause-seconds cannot be negative")
    fetch = WebullOptionTickFetcher(WebullClient(WebullCredentials.from_local_env()))
    request_times = []

    def measured_fetch(contract):
        request_times.append(datetime.now(UTC))
        return fetch(contract)

    sampler = OptionReadinessSampler(measured_fetch, lambda: datetime.now(UTC))
    # Run one round at a time so requested cadence is intentional and visible.
    # The aggregate composition keeps the implementation independent of raw data.
    reports = []
    for index in range(args.rounds):
        reports.append(sampler.sample(args.contract, 1).redacted_dict())
        if index + 1 < args.rounds:
            time.sleep(args.pause_seconds)
    # Re-sample with a recording fetch is unnecessary: aggregate the per-round
    # counters and expose the requested cadence separately.
    keys = ("attempted_requests", "successful_requests", "failed_requests", "received_ticks", "execution_shaped_ticks", "normalized_executions", "notional_ready_executions", "provider_timestamped_ticks", "identified_ticks", "reliably_identified_ticks")
    result = {key: sum(int(report[key]) for report in reports) for key in keys}
    intervals = [(later - earlier).total_seconds() for earlier, later in zip(request_times, request_times[1:])]
    result.update({
        "requested_contracts": len(args.contract), "sample_rounds": args.rounds,
        "requested_pause_seconds": args.pause_seconds,
        "mean_request_interval_seconds": round(mean(intervals), 3) if intervals else None,
        "max_request_interval_seconds": round(max(intervals), 3) if intervals else None,
        "reconnect_validation": "Use the live monitoring status after an intentional stop/start or provider disconnect; this bounded HTTP probe cannot assert MQTT reconnects.",
    })
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

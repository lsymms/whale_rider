# Live Webull Monitoring — Status

Last updated: 2026-09-16

## Completed

- Committed backend ingestion work in `0379732` (`Add resilient live Webull ingestion`).
- Sent a Telegram notification for commit `0379732`.
- Verified the configured production Webull credentials through read-only calls:
  - authentication and account-read access are verified;
  - stock snapshot access is verified.
- Added an SDK-backed MQTT stock-feed adapter, bounded selected-option tick polling, reconnect backoff, rolling polling quota enforcement, reliable-identity duplicate protection, and feed-gap recording. Ticks lacking a proven provider execution identity remain visible for safe ambiguous-identity handling.
- Added attempt/activity freshness tracking and safe monitoring status data.
- Added sanitized invalid-symbol handling. `INVALID_SYMBOL` now identifies the submitted option symbol in the UI without exposing raw provider responses, account data, or credentials.
- Passed direct focused backend test execution, Python compilation, and whitespace validation.
- Restored verification through the host-local regression workflow. On 2026-09-16 it passed 10 frontend tests, the frontend production build, 106 Python unit/replay/e2e tests, documentation validation, and 11 JavaScript contract cases.
- Fixed healthy stock-loop pacing so an explicit Stop request cannot be starved by immediate empty/replayed receive cycles.
- Corrected duplicate semantics: only provider execution IDs explicitly marked reliable are deduplicated; ticks without proven identity remain available for safe ambiguous-identity handling.
- Committed the verified monitoring controls and lifecycle corrections in `3873a72` (`Complete live monitoring controls`).
- Sent the Telegram commit update for `3873a72` (accepted message ID 39).
- Verified the official read-only option-chain endpoint on 2026-09-16: `GET /trading/instruments/options/contracts/list` returned listed NVDA contracts using the configured production credentials. The local picker uses only provider-returned IDs and minimal static contract metadata.
- Re-ran the redacted capability probe with a provider-returned contract ID. Authentication, account read, stock snapshot, and option snapshot all returned HTTP 200 / `verified`.
- Passed the host-local regression after adding the option-chain picker: 11 frontend tests, frontend production build, 108 Python tests, documentation validation, and 11 JavaScript contract cases.
- Committed the option-chain picker in `7a1072d` (`Add Webull option chain picker`) and sent its Telegram update (accepted message ID 42).
- Added the requested chain presentation: expiry-date groups are ascending, contracts are ordered by strike within each group, Calls are displayed on the left, and Puts on the right. Committed in `158d447` (`Sort option chain by expiry and strike`); Telegram accepted the update (message ID 43).
- Removed the local 500-contract option-chain cap. Every contract returned in Webull's response page is now retained; a 501-contract regression case passes.
- Committed the cap removal in `49b72d5` (`Remove option chain result cap`) and sent its Telegram update (accepted message ID 44).
- Updated the regression runner to mirror both executable source/tests and dependencies to the host-local filesystem. The complete run passed 13 frontend tests, a frontend production build, 112 Python tests, documentation validation, and 11 JavaScript contract cases.

## In Progress

- No implementation work is currently in progress.

## Test Runner Note

- The mapped workspace can be unreliable for Python imports and npm native modules. Run `scripts/run-regression.ps1`, which mirrors executable source and dependencies to `%LOCALAPPDATA%\WhaleRider\regression` before executing the full suite. Do not treat direct mapped-workspace test execution as the release gate.
- In particular, direct `pytest`, compilation, or bytecode-cache writes from `W:` can hang or fail with a `PermissionError` while replacing a `__pycache__/*.pyc` file. Do not delete cache files or loosen permissions as a workaround. Stop only the test process you started, then re-run `scripts/run-regression.ps1`; its host-local mirror avoids the SMB/mapped-drive locking behavior. Run the script without `-SkipDependencyInstall` if `%LOCALAPPDATA%\WhaleRider\regression\python-deps` is missing or incomplete.

## Remaining Work

1. Run the bounded live readiness measurement during market hours for the intended selected contracts, then retain its redacted aggregate output with the deployment evidence:

   `python scripts/measure-webull-options.py --contract NVDA260918C00150000:NVDA --rounds 6 --pause-seconds 10`

   It measures response cadence, request failures, payloads shaped as executions, timestamp/identity availability, and how many events have enough fields for a calculated option notional. It never broad-scans contracts, submits brokerage requests, or prints provider payloads/secrets.
2. Observe the Live market monitoring health panel through a stock-stream reconnect and option polling cycle. Confirm selected-scope coverage and no persistent gaps before enabling option-driven rules. A successful snapshot or readiness request confirms endpoint access, not complete real-time OPRA operational readiness.

## Safety Boundaries

- Monitoring is read-only. No Webull order, preview, cancellation, or account-write endpoint is used.
- Secrets, account values, raw provider payloads, and signed request data must not be written to this file.


## Full option polling coverage ? December 1, 2026

The option scheduler now completes a full rotation before repeating any contract. It starts with never-checked and oldest checkpoints after restart, admits newly discovered contracts into the current sweep, drops removed contracts from the pending queue, and gives failed requests one turn per sweep. Six HTTP workers share the existing rolling limit of 55 request starts per minute in production (27 in sandbox). No quantity, activity, or strike filter changes the order.

Scheduling loads only the small persisted coverage records when the watched scope changes. It no longer scans trade activity or underlying-price history between batches. Each successful request still ingests the latest available tick window, including restart catch-up, through persistent ingestion receipts to suppress repeats.

The ingestion status and settings feed rows now show requests in the last minute, the actual last sweep duration, contracts remaining in the current sweep, and the oldest successfully checked contract. Unknown coverage, failed polls, overdue sweeps, and stalled workers produce a coverage warning. A successful request alone no longer makes incomplete coverage healthy. With 982 contracts, the configured production cap implies a nominal full sweep of about 18 minutes; actual durations include HTTP and storage work. The 1,200-tick response window can fill before a revisit, so polling does not guarantee complete capture of high-volume contracts.

Webull's current [Data Streaming API documentation](https://developer.webull.com/apis/docs/market-data-api/data-streaming-api/) lists US stocks, ETFs, futures, crypto, and event contracts as supported categories; options are absent. The installed SDK's `US_OPTION` enum does not establish streaming availability. Option streaming has therefore not been enabled or represented as verified; a separate provider or explicit confirmation from Webull is needed before changing transport.


### Quote enrichment for trade alerts

Trade ticks can omit bid/ask entirely. When an execution triggers an alert, the monitor now requests a stock or option snapshot for that instrument. Notifications append bid/ask and sizes as **current quote** fields. Quote timestamps and delay remain available internally but are omitted from the notification; the existing execution Observed, Retrieved, and delay fields remain in place. Current snapshots are not historical quotes at the execution time; direct execution quote fields retain their original labels. Missing conditions and execution exchanges are not inferred from snapshot or contract-listing metadata.

Quote lookups run only for triggered alerts and reuse a ten-second cache per instrument. Option lookups share the snapshot endpoint quota with open-interest collection, separately from the tick polling quota. A failed or rate-limited lookup leaves the trade alert deliverable with an explicit lookup status.

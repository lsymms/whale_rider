# Backend market monitoring

The backend starts the watch supervisor during application startup and joins its workers during shutdown. The browser manages saved settings and reads results; opening the browser is not required for ingestion. An empty watchlist makes no market requests. Missing credentials leave settings and saved trades available with a configuration message.

Watch settings live in SQLite under `watch_settings`. `GET /api/v1/settings/watchlist` reads them and `PUT` replaces the validated configuration:

```json
{
  "stock_symbols": ["AAPL"],
  "option_contracts": [{"instrument_id": "AAPL261218C00300000", "underlying": "AAPL"}],
  "option_chains": ["NVDA"]
}
```

Stocks, individual options, and entire option chains are independent selections. Changes apply automatically after saving. Contract discovery follows every provider `pagination_key` and refreshes every 15 minutes. It discovers metadata for individually selected contracts too, without subscribing to the rest of their chain. Failed discovery retries after one minute. Removing a watch stops future scheduled requests; saved records are retained and excluded from the active watch results.

The hosted supervisor uses separate paced REST polling workers for stocks and options. Its request interval is at least 1.3 seconds per endpoint in production and 2.6 seconds in sandbox, with at least ten seconds between polls of one instrument. Large chains increase the cycle duration; this is not a guarantee of complete market coverage. Quota/authentication errors back off the endpoint for one minute. The older MQTT adapter remains available to isolated ingestion consumers but is not started by the webapp host.

## History and retention

Startup requests the maximum recent tick window exposed by the installed official SDK: 1,000 stock ticks and 1,200 option ticks, using the singular `symbol` parameter and `x-version: v3`. Continuous polling requests the same maximum. Neither verified tick request class exposes a date boundary or history cursor. Webull's option-tick page describes time-range retrieval, but it does not expose a usable paging schema in the accessible reference. We do not invent date parameters or claim a complete historical backfill.

`GET /api/v1/ingestion/status` reports startup progress, discovery failures, scope, and estimated poll cycles. `GET /api/v1/market/coverage` returns per-instrument attempt status and the history limitation. All historical coverage is explicitly marked incomplete.

`watched_ticks` retains the largest **10,000 trades by dollar notional per asset type and exact instrument**. Ties prefer newer timestamps. Stock notional is price times shares; option notional additionally uses the provider's contract multiplier. Unrankable records retain their original payload and are ranked after metadata becomes available. They sort after calculable trades when enforcing the cap. A later contract lookup enriches saved ticks even if those ticks have already left the provider's recent window.

Each saved record contains the original tick payload, contract metadata, response-envelope metadata (including delay when supplied), normalized quantities/prices/timestamps, source mode, receipt time, and identity quality. Deduplication uses provider IDs when supplied, scoped to the instrument. Otherwise it uses a payload hash plus occurrence count within each response, preserving identical prints within a batch while avoiding repeated polling copies. That fallback cannot establish exchange-level identity and is labelled unreliable.

The biggest-trades panel reads SQLite and filters to the saved active watch scope, so it remains populated after backend restarts. Metadata is available in each trade row. Secrets and account responses are never stored in the tick table.

## Restart protection

Tick identities are also recorded in `tick_ingestion_receipts`, independently of the largest-10,000 payload cap. Receipts persist through restarts and pruning. Known identities are skipped before normalization/insertion; changing contract metadata can update a retained tick in place, without counting it as a new trade. Receipt claims, tick writes, pruning, and per-instrument ingestion state commit in one transaction, so a failed write remains retryable.

A previously processed instrument uses `restart_catchup` on its first poll after restart, rather than repeating initial history ingestion. The API still returns its overlapping recent window; the durable identity check accepts only unseen ticks. No timestamp cutoff is used, so a previously unseen delayed print or another trade with the same timestamp can still be ingested. Successful empty responses also establish ingestion state.

Migration 004 seeds receipts from existing retained ticks and initializes history state from retained data and successful coverage records. Identities of ticks pruned before this migration cannot be reconstructed. Receipts store identities only and grow with distinct observations; full payload retention remains capped. Where Webull supplies no execution ID, duplicate detection retains the same payload-hash/occurrence limitation described above.

## Trade filters, pages, and CSV

`GET /api/v1/market/biggest-trades` accepts `ticker`, `asset_type`, an exact `instrument`, `min_size`/`max_size`, `min_notional`/`max_notional`, and inclusive `observed_from`/`observed_to` timestamps. Size means shares for stocks or contracts for options. API timestamps require a timezone; browser date controls use local time and convert it to UTC. The observation timestamp is the provider's trade time.

Use `sort_by=notional|size|observed_at|price`, `sort_order=asc|desc`, `page` (starting at 1), and `page_size` (1-100, default 20). Responses include `total`, `total_pages`, `page`, and `page_size`. Sorting uses event time and the stored row ID as tie breakers. The count and page share one database snapshot. The first browser page refreshes every five seconds; later pages pause automatic refresh while being reviewed. New ingestion or pruning can change results between separate page requests.

`GET /api/v1/market/trades.csv` shares the same filters, scope, and ordering, but exports all matching retained trades regardless of page or page size. It streams rows from a database snapshot and includes sizes, units, prices, notionals, UTC timestamps, provenance, and raw tick/contract/feed metadata. In the browser, **Apply filters** controls both the table and **Download matching CSV**; editing a filter without applying it does not change the export. Invalid ranges are rejected, and an empty match produces a header-only CSV.

## Verification

Tests cover automatic startup from saved settings, restart persistence, live scope changes, options-only scopes, paginated chain discovery, exact 10,000-record retention, metadata enrichment, duplicate handling, malformed payload retention, and worker shutdown. Browser smoke testing uses an isolated test server and checks saving/reloading stocks, selected options and full chains, automatic trade arrival, a single biggest-trades panel, and metadata inspection.

Read-only production checks on September 29, 2026 returned HTTP 200 with 1,000 AAPL stock ticks and 883 ticks for one listed AAPL option. A second contract page returned another 1,000 entries and a different first symbol. These samples verify the response shape and pagination, not full-market coverage or unrestricted historical access.

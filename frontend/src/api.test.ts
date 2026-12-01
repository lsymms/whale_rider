import { describe, expect, it } from "vitest";
import { ingestionStatus, loadLocalApiStatus, localApiBase, localApi, probeCapabilities, type FetchLike } from "./api";
import { capabilityRows } from "./capabilityView";
import { feedRows, ingestionRows } from "./ingestionView";

function response(body: object, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

describe("local browser API client", () => {
  it("uses same-origin health and capability routes", async () => {
    const calls: Array<[RequestInfo | URL, RequestInit | undefined]> = [];
    const fetcher: FetchLike = async (path, options) => {
      calls.push([path, options]);
      return String(path).endsWith("/health")
        ? response({ status: "ok", database: "ready" })
        : response({ capabilities: { authentication: { state: "verified" }, stock_snapshot: { state: "unavailable", code: "MARKET_DATA_NOT_SUBSCRIBED" } } });
    };
    const status = await loadLocalApiStatus(fetcher, "/api/v1");
    expect(status.mode).toBe("live");
    expect(calls.map(([path]) => path)).toEqual(["/api/v1/health", "/api/v1/capabilities"]);
    expect(calls.every(([, options]) => options?.credentials === "same-origin")).toBe(true);
    if (status.mode === "live") expect(status.connections.map((item) => item.state)).toEqual(["healthy", "healthy", "unavailable", "degraded"]);
  });

  it("uses mock fallback only when the local API cannot be reached", async () => {
    const unavailable: FetchLike = async () => { throw new TypeError("Failed to fetch"); };
    await expect(loadLocalApiStatus(unavailable, "/api/v1")).resolves.toEqual({ mode: "fallback", reason: "Failed to fetch" });
  });

  it("rejects browser configuration that could send local data off-host", () => {
    expect(() => localApiBase("https://example.test/api")).toThrow("same-origin");
    expect(() => localApiBase("//example.test/api")).toThrow("same-origin");
    expect(localApiBase("/local-api/")).toBe("/local-api");
  });

  it("posts an explicit same-origin probe and redacts unsupported provider fields", async () => {
    const calls: Array<[RequestInfo | URL, RequestInit | undefined]> = [];
    const fetcher: FetchLike = async (path, options) => {
      calls.push([path, options]);
      return response({
      source: "operator_probe",
      option_snapshot_symbol: "AAPL<script>",
        capabilities: {
          authentication: { state: "verified", http_status: 200, evidence_hash: "should-not-reach-ui" },
          account_read: { state: "unavailable", code: "INVALID_TOKEN", raw_error: "secret" },
          stock_snapshot: { state: "unavailable", code: "MARKET_DATA_NOT_SUBSCRIBED" },
          option_snapshot: { state: "unknown", code: "bad provider error" },
        },
      });
    };
    const report = await probeCapabilities(fetcher, "/api/v1");
    expect(calls).toHaveLength(1);
    expect(calls[0][0]).toBe("/api/v1/capabilities/probe");
    expect(calls[0][1]?.method).toBe("POST");
    expect(calls[0][1]?.credentials).toBe("same-origin");
    expect(report.capabilities.authentication).toEqual({ state: "verified", code: null, httpStatus: 200 });
    expect(report.capabilities.account_read).toEqual({ state: "unavailable", code: "INVALID_TOKEN", httpStatus: null });
    expect(report.capabilities.option_snapshot.code).toBeNull();
    expect(report.optionSnapshotSymbol).toBeNull();
  });

  it("keeps a sanitized requested option only for an INVALID_SYMBOL response", async () => {
    const fetcher: FetchLike = async () => response({
      source: "operator_probe",
      option_snapshot_symbol: "AAPL260918C00200000",
      capabilities: { option_snapshot: { state: "unknown", code: "INVALID_SYMBOL", http_status: 400 } },
    });
    const report = await probeCapabilities(fetcher, "/api/v1");
    expect(report.optionSnapshotSymbol).toBe("AAPL260918C00200000");
    expect(capabilityRows(report).find((row) => row.label === "Option snapshots")?.detail).toBe("INVALID_SYMBOL: AAPL260918C00200000");
  });

  it("builds safe capability view rows without values or raw errors", () => {
    const rows = capabilityRows({ source: "operator_probe", optionSnapshotSymbol: "AAPL260918C00200000", capabilities: {
      authentication: { state: "verified", code: null, httpStatus: 200 },
      account_read: { state: "unavailable", code: "INVALID_TOKEN", httpStatus: null },
      stock_snapshot: { state: "unavailable", code: "MARKET_DATA_NOT_SUBSCRIBED", httpStatus: 403 },
      option_snapshot: { state: "unknown", code: "INVALID_SYMBOL", httpStatus: null },
    } });
    expect(rows).toEqual([
      { label: "Authentication", state: "verified", detail: "HTTP 200" },
      { label: "Account read", state: "unavailable", detail: "INVALID_TOKEN" },
      { label: "Stock snapshots", state: "unavailable", detail: "MARKET_DATA_NOT_SUBSCRIBED" },
      { label: "Option snapshots", state: "unknown", detail: "INVALID_SYMBOL: AAPL260918C00200000" },
    ]);
  });

  it("uses explicit same-origin ingestion lifecycle calls and strips raw worker details", async () => {
    const calls: Array<[RequestInfo | URL, RequestInit | undefined]> = [];
    const statusBody = { state: "running", stock_symbols: ["NVDA", "AMD"], option_contracts: ["NVDA-C"], started_at: "2026-09-15T14:00:00+00:00", stopped_at: null, last_stock: { raw_error: "secret" }, last_options: { provider_payload: "private", invalid_symbol: "AAPL260918C00200000" } };
    const fetcher: FetchLike = async (path, options) => { calls.push([path, options]); return response(statusBody); };
    const initial = await ingestionStatus(fetcher, "/api/v1");
    const started = await localApi.startIngestion(["NVDA"], [{ instrument_id: "NVDA-C", underlying: "NVDA" }], fetcher, "/api/v1");
    const stopped = await localApi.stopIngestion(fetcher, "/api/v1");
    expect(initial).toEqual({ state: "running", stockSymbolCount: 2, optionContractCount: 1, startedAt: "2026-09-15T14:00:00+00:00", stoppedAt: null, stock: { state: "unknown", lastEventAt: null, freshnessSeconds: null, reconnects: null, duplicates: null, gaps: null, invalidSymbol: null }, options: { state: "unknown", lastEventAt: null, freshnessSeconds: null, reconnects: null, duplicates: null, gaps: null, invalidSymbol: "AAPL260918C00200000" } });
    expect(started.stockSymbolCount).toBe(2);
    expect(stopped.optionContractCount).toBe(1);
    expect(calls.map(([path]) => path)).toEqual(["/api/v1/ingestion/status", "/api/v1/ingestion/start", "/api/v1/ingestion/stop"]);
    expect(calls.map(([, init]) => init?.method)).toEqual(["GET", "POST", "POST"]);
    expect(calls.every(([, init]) => init?.credentials === "same-origin")).toBe(true);
    expect(calls[1][1]?.body).toBe(JSON.stringify({ stock_symbols: ["NVDA"], option_contracts: [{ instrument_id: "NVDA-C", underlying: "NVDA" }] }));
  });

  it("adds a biggest-trades ticker through the same-origin watchlist route", async () => {
    const calls: Array<[RequestInfo | URL, RequestInit | undefined]> = [];
    const fetcher: FetchLike = async (path, options) => { calls.push([path, options]); return response({ watched_tickers: ["AAPL"], ticker: null, asset_type: null, trades: [] }); };
    const result = await localApi.addBiggestTradesTicker("AAPL", fetcher, "/api/v1");
    expect(result.watched_tickers).toEqual(["AAPL"]);
    expect(calls[0][0]).toBe("/api/v1/market/biggest-trades/watchlist");
    expect(calls[0][1]?.method).toBe("POST");
    expect(calls[0][1]?.body).toBe(JSON.stringify({ ticker: "AAPL" }));
    expect(calls[0][1]?.credentials).toBe("same-origin");
  });

  it("maps lifecycle status to redacted UI rows", () => {
    expect(ingestionRows({ state: "stopped", stockSymbolCount: 3, optionContractCount: 2, startedAt: null, stoppedAt: "2026-09-15T14:05:00+00:00", stock: { state: "unknown", lastEventAt: null, freshnessSeconds: null, reconnects: null, duplicates: null, gaps: null, invalidSymbol: null }, options: { state: "unknown", lastEventAt: null, freshnessSeconds: null, reconnects: null, duplicates: null, gaps: null, invalidSymbol: null } })).toEqual([
      { label: "Lifecycle", detail: "stopped" }, { label: "Scope", detail: "3 stocks / 2 option contracts" },
      { label: "Started", detail: "Not started" }, { label: "Stopped", detail: "2026-09-15T14:05:00+00:00" },
    ]);
  });

  it("shows a sanitized invalid market symbol without provider error content", () => {
    const status = {
      state: "running" as const, stockSymbolCount: 1, optionContractCount: 1, startedAt: null, stoppedAt: null,
      stock: { state: "healthy" as const, lastEventAt: null, freshnessSeconds: 1, reconnects: 0, duplicates: 0, gaps: 0, invalidSymbol: null },
      options: { state: "degraded" as const, lastEventAt: null, freshnessSeconds: null, reconnects: 0, duplicates: 0, gaps: 0, invalidSymbol: "AAPL260918C00200000" },
    };
    expect(feedRows(status)[1]).toEqual({ label: "Option polling", detail: "degraded — INVALID_SYMBOL: AAPL260918C00200000 / Awaiting first event" });
  });

  it("loads provider-returned option contracts through the same-origin local API", async () => {
    const calls: Array<[RequestInfo | URL, RequestInit | undefined]> = [];
    const fetcher: FetchLike = async (path, options) => { calls.push([path, options]); return response({ underlying: "NVDA", contracts: [{ instrument_id: "NVDA260918C00150000", underlying: "NVDA", expiry: "2026-09-18", right: "CALL", strike: "150" }] }); };
    const result = await localApi.optionContracts("NVDA", fetcher, "/api/v1");
    expect(result.contracts[0].instrument_id).toBe("NVDA260918C00150000");
    expect(calls[0][0]).toBe("/api/v1/option-contracts?underlying=NVDA");
    expect(calls[0][1]?.credentials).toBe("same-origin");
  });

  it("loads contract rows for one expiration through the same-origin local API", async () => {
    const calls: Array<[RequestInfo | URL, RequestInit | undefined]> = [];
    const fetcher: FetchLike = async (path, options) => { calls.push([path, options]); return response({ underlying: "NVDA", contracts: [] }); };
    await localApi.optionContractsForExpiry("NVDA", "2026-09-18", fetcher, "/api/v1");
    expect(calls[0][0]).toBe("/api/v1/option-contracts?underlying=NVDA&expiry=2026-09-18");
  });

  it("shows full option coverage health and actual sweep throughput", async () => {
    const fetcher: FetchLike = async () => response({
      state: "running", stock_symbols: ["GME"], option_contracts: ["GME290119C00032000"],
      options: { state: "degraded", requested_contracts: 982, polled_contracts: 6,
        effective_cycle_seconds: 1071, oldest_contract: "GME290119C00032000",
        oldest_success_age_seconds: 3600, requests_last_minute: 54,
        stalled_workers: 0, last_sweep_seconds: 1080, sweep_remaining_contracts: 976,
        coverage_warning: "Some contracts are overdue for polling" },
    });
    const status = await ingestionStatus(fetcher, "/api/v1");
    const row = feedRows(status)[1].detail;
    expect(row).toContain("coverage 6/982");
    expect(row).toContain("54 requests in last minute");
    expect(row).toContain("last sweep 18 min");
    expect(row).toContain("976 remaining this sweep");
    expect(row).toContain("GME290119C00032000: 60 min since successful poll");
    expect(row).toContain("WARNING: Some contracts are overdue for polling");
  });

});

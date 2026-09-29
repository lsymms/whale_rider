import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { OverviewMonitor } from "./App";
import type { BiggestTradesResponse } from "./api";

const trades: BiggestTradesResponse = {
  watched_tickers: ["NVDA"], ticker: null, asset_type: null,
  trades: [{ id: "42", ticker: "NVDA", instrument: "NVDA", asset_type: "stock", quantity: "100", price: "150", notional: "15000", observed_at: "2026-09-16T14:30:00Z", source_mode: "stream" }],
};
const render = (result: BiggestTradesResponse | null, error: string | null = null) => renderToStaticMarkup(
  <OverviewMonitor live ingestion={null} trades={result} error={error} inspect={() => {}} />,
);

describe("overview monitoring", () => {
  it("renders API executions for a configured watchlist without mock events", () => {
    const html = render(trades);
    expect(html).toContain("NVDA");
    expect(html).toContain("100 shares × $150");
    expect(html).toContain("$15000");
    expect(html).not.toContain("WR-1042");
    expect(html).not.toContain("not exposed");
  });

  it("distinguishes loading, an empty watchlist, and waiting for executions", () => {
    expect(render(null)).toContain("Loading monitored executions");
    expect(render({ ...trades, trades: [], watched_tickers: [] })).toContain("Configure a watchlist");
    expect(render({ ...trades, trades: [] })).toContain("No qualifying executions");
  });

  it("keeps the last executions visible and reports refresh failures", () => {
    const html = render(trades, "Local API returned HTTP 503.");
    expect(html).toContain("$15000");
    expect(html).toContain("REFRESH FAILED");
    expect(html).toContain("HTTP 503");
  });
});

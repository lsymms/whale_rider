import { describe, expect, it } from "vitest";
import { appliedTradeFilters, isSummarizedTick, tradeRetrievalTiming } from "./BiggestTrades";
import { localApi, tradeQueryString, type FetchLike } from "./api";

describe("trade search", () => {
  it("shares filters and ordering between paged reads and full CSV downloads", async () => {
    const filters = { ticker: "AAPL", min_size: "10", max_notional: "250000", observed_from: "2026-09-29T14:00:00Z", sort_by: "size" as const, sort_order: "asc" as const, page: 3, page_size: 50 };
    const calls: string[] = [];
    const fetcher: FetchLike = async (input) => { calls.push(String(input)); return new Response(JSON.stringify({ trades: [], total: 0 }), { status: 200 }); };
    await localApi.queryTrades(filters, fetcher, "/api/v1");
    const page = new URL(calls[0], "http://localhost").searchParams;
    const csv = new URL(localApi.tradesCsvUrl(filters), "http://localhost").searchParams;
    expect(page.get("page")).toBe("3");
    expect(page.get("page_size")).toBe("50");
    expect(csv.has("page")).toBe(false);
    expect(csv.has("page_size")).toBe(false);
    page.delete("page"); page.delete("page_size");
    expect(csv.toString()).toBe(page.toString());
  });

  it("keeps zero bounds and drops empty controls", () => {
    expect(tradeQueryString({ min_size: "0", max_size: "", ticker: "" })).toBe("?min_size=0");
  });

  it("normalizes instruments and converts time controls to UTC", () => {
    const draft = { instrument: " aapl-c ", observed_from: "2026-09-29T10:00:00-04:00", observed_to: "2026-09-29T11:00:00-04:00" };
    const result = appliedTradeFilters(draft);
    expect(result.instrument).toBe("AAPL-C");
    expect(result.observed_from).toBe("2026-09-29T14:00:00.000Z");
    expect(draft.instrument).toBe(" aapl-c ");
  });

  it("rejects inverted limits and invalid times before applying", () => {
    expect(() => appliedTradeFilters({ min_size: "20", max_size: "10" })).toThrow();
    expect(() => appliedTradeFilters({ min_notional: "Infinity" })).toThrow();
    expect(() => appliedTradeFilters({ observed_from: "bad date" })).toThrow();
    expect(() => appliedTradeFilters({ observed_from: "2026-09-30T00:00:00Z", observed_to: "2026-09-29T00:00:00Z" })).toThrow();
  });

  it("calculates and formats observed-to-retrieved delay", () => {
    expect(tradeRetrievalTiming({ observed_at: "2026-10-08T16:47:27.978Z", received_at: "2026-10-08T16:49:28.943Z" })).toMatchObject({ delayMilliseconds: 120965, delay: "2m 1.0s" });
    expect(tradeRetrievalTiming({ observed_at: "2026-10-08T16:47:27.978Z", received_at: null }).delay).toBe("Unavailable");
    expect(tradeRetrievalTiming({ observed_at: "2026-10-08T16:47:28.000Z", received_at: "2026-10-08T16:47:27.500Z" }).delay).toContain("clock skew");
  });

  it("identifies premarket bars that are stored as summarized ticks", () => {
    expect(isSummarizedTick({ raw: { summarized_tick: true, summary_interval: "M1" } })).toBe(true);
    expect(isSummarizedTick({ raw: { side: "N" } })).toBe(false);
  });
});

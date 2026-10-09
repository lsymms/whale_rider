import { describe, expect, it } from "vitest";
import { linePoints, rankedContracts } from "./OpenInterest";

describe("open interest chart", () => {
  it("plots a single value and a changing history without invalid coordinates", () => {
    const point = (sample_date: string, open_interest: number) => ({ instrument: "GME-C", underlying: "GME", sample_date, open_interest, quote_time: null, received_at: `${sample_date}T14:00:00Z` });
    expect(linePoints([point("2026-10-07", 100)])).toMatch(/^\d+(\.\d+)?,\d+(\.\d+)?$/);
    expect(linePoints([point("2026-10-07", 100), point("2026-10-08", 125)]).split(" ")).toHaveLength(2);
  });

  it("ranks contracts by the magnitude of their latest OI change", () => {
    const contract = (instrument: string, change: number | null, current: number | null, strike: string) => ({ instrument, underlying: "GME", expiry: "2026-10-16", right: "CALL" as const, strike, latest_open_interest: current, open_interest_change: change, latest_sample_date: "2026-10-09" });
    expect(rankedContracts([contract("flat", 2, 500, "20"), contract("whale", -30, 100, "25"), contract("whale-high-oi", 30, 900, "30"), contract("new", null, null, "35")]).map((item) => item.instrument)).toEqual(["whale-high-oi", "whale", "flat", "new"]);
  });
});

import { describe, expect, it } from "vitest";
import { linePoints } from "./OpenInterest";

describe("open interest chart", () => {
  it("plots a single value and a changing history without invalid coordinates", () => {
    const point = (sample_date: string, open_interest: number) => ({ instrument: "GME-C", underlying: "GME", sample_date, open_interest, quote_time: null, received_at: `${sample_date}T14:00:00Z` });
    expect(linePoints([point("2026-10-07", 100)])).toMatch(/^\d+(\.\d+)?,\d+(\.\d+)?$/);
    expect(linePoints([point("2026-10-07", 100), point("2026-10-08", 125)]).split(" ")).toHaveLength(2);
  });
});

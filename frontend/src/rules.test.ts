import { describe, expect, it } from "vitest";
import { alertRuleTypeLabel, alertWatchItems } from "./App";

describe("alert watchlist choices", () => {
  it("uses human-readable rule types in saved rule headings", () => {
    expect(alertRuleTypeLabel("A01")).toBe("Single trade threshold");
    expect(alertRuleTypeLabel("A03")).toBe("1-minute aggregate");
  });

  it("offers stocks, all-options chains, and only explicitly watched contracts", () => {
    const items = alertWatchItems({
      stock_symbols: ["GME", "AAPL"],
      option_chains: ["GME"],
      option_contracts: [{ instrument_id: "GME261002C00005000", underlying: "GME" }],
    });

    expect(items.map((item) => item.label)).toEqual([
      "AAPL - stock",
      "GME - all options",
      "GME - stock",
      "GME261002C00005000 - individual option",
    ]);
    expect(items.find((item) => item.key === "chain:GME")).toMatchObject({ assetType: "option", universe: "GME" });
    expect(items.find((item) => item.key === "stock:GME")).toMatchObject({ assetType: "stock", universe: "GME" });
  });

  it("does not expand an all-options chain into individual contracts", () => {
    expect(alertWatchItems({ stock_symbols: [], option_chains: ["GME"], option_contracts: [] })).toEqual([
      { key: "chain:GME", label: "GME - all options", assetType: "option", universe: "GME" },
    ]);
  });
});

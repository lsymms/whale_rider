import type { FeedActivity, IngestionStatus } from "./api";

export interface IngestionRow { label: string; detail: string }

export function ingestionRows(status: IngestionStatus | null): IngestionRow[] {
  if (!status) return [{ label: "Lifecycle", detail: "Status has not been loaded" }];
  return [
    { label: "Lifecycle", detail: status.state },
    { label: "Scope", detail: `${status.stockSymbolCount} stocks / ${status.optionContractCount} option contracts` },
    { label: "Started", detail: status.startedAt ?? "Not started" },
    { label: "Stopped", detail: status.stoppedAt ?? "Not stopped" },
  ];
}

function feedDetail(feed: FeedActivity): string {
  if (feed.freshnessSeconds === null) return feed.lastEventAt ? `Last event ${feed.lastEventAt}` : "Awaiting first event";
  return `${feed.freshnessSeconds}s old${feed.gaps ? ` / ${feed.gaps} gap${feed.gaps === 1 ? "" : "s"}` : ""}`;
}

export function feedRows(status: IngestionStatus | null): IngestionRow[] {
  if (!status) return [{ label: "Stock polling", detail: "Status has not been loaded" }, { label: "Option polling", detail: "Status has not been loaded" }];
  const detail = (name: string, feed: FeedActivity) => ({ label: name, detail: `${feed.state} — ${feed.invalidSymbol ? `INVALID_SYMBOL: ${feed.invalidSymbol} / ` : ""}${feedDetail(feed)}${feed.reconnects ? ` / ${feed.reconnects} reconnect${feed.reconnects === 1 ? "" : "s"}` : ""}${feed.duplicates ? ` / ${feed.duplicates} duplicates ignored` : ""}` });
  const visible = (name: string, feed: FeedActivity) => {
    const row = detail(name, feed);
    const coverage = feed.requestedContracts !== null && feed.requestedContracts !== undefined ? ` / coverage ${feed.polledContracts ?? 0}/${feed.requestedContracts}` : "";
    const delay = feed.effectiveCycleSeconds !== null && feed.effectiveCycleSeconds !== undefined ? ` / poll ${feed.effectiveCycleSeconds}s` : "";
    return { ...row, detail: `${row.detail}${coverage}${delay}` };
  };
  return [visible("Stock polling", status.stock), visible("Option polling", status.options)];
}

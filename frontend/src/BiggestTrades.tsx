import { useEffect, useState } from "react";
import { localApi, type BiggestTrade, type BiggestTradesResponse, type TradeFilters, type WatchSettings } from "./api";

const defaults: TradeFilters = { ticker: "", asset_type: "", instrument: "", min_size: "", max_size: "", min_notional: "", max_notional: "", observed_from: "", observed_to: "", sort_by: "notional", sort_order: "desc" };
const savedTradeFilters = (): TradeFilters => { try { return { ...defaults, ...JSON.parse(localStorage.getItem("whale-rider.trade-filters") ?? "{}") }; } catch { return { ...defaults }; } };
function filterDraft(filters: TradeFilters): TradeFilters {
  const draft = { ...filters };
  for (const key of ["observed_from", "observed_to"] as const) {
    if (!draft[key]) continue;
    const date = new Date(draft[key]);
    if (Number.isNaN(date.valueOf())) continue;
    const pad = (value: number) => String(value).padStart(2, "0");
    draft[key] = `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
  }
  return draft;
}
const errorText = (reason: unknown) => reason instanceof Error ? reason.message : "The trade request failed.";

export function appliedTradeFilters(draft: TradeFilters): TradeFilters {
  const result = { ...draft, instrument: draft.instrument?.trim().toUpperCase() };
  for (const key of ["observed_from", "observed_to"] as const) {
    if (draft[key]) {
      const date = new Date(draft[key]);
      if (Number.isNaN(date.valueOf())) throw new Error("Enter a valid observation time.");
      result[key] = date.toISOString();
    }
  }
  if (result.observed_from && result.observed_to && result.observed_from > result.observed_to) throw new Error("Observed from must be earlier than observed to.");
  for (const [low, high] of [["min_size", "max_size"], ["min_notional", "max_notional"]] as const) {
    for (const key of [low, high]) {
      if (result[key] && (!Number.isFinite(Number(result[key])) || Number(result[key]) < 0)) throw new Error("Size and notional limits must be nonnegative numbers.");
    }
    if (result[low] && result[high] && Number(result[low]) > Number(result[high])) throw new Error("A minimum cannot exceed its maximum.");
  }
  return result;
}

function tradeSide(trade: BiggestTrade): string {
  if (isSummarizedTick(trade)) return "Summarized";
  const code = typeof trade.raw?.side === "string" ? trade.raw.side.trim().toUpperCase() : "";
  // Webull lists G/L but does not document their meanings. Preserve unknown codes.
  return ({ B: "Buy", S: "Sell", N: "Neutral", BUY: "Buy", SELL: "Sell" } as Record<string, string>)[code] ?? (code ? `Unknown (${code})` : "Unknown");
}

function optionType(trade: BiggestTrade): "Call" | "Put" | "Unknown" | "?" {
  if (trade.asset_type !== "option") return "?";
  const value = trade.contract_metadata?.option_type ?? trade.contract_metadata?.right;
  const right = typeof value === "string" ? value.toUpperCase() : "";
  if (right === "CALL" || right === "C") return "Call";
  if (right === "PUT" || right === "P") return "Put";
  const symbolRight = /^[A-Z0-9.]+\s*\d{6}([CP])\d{8}$/.exec(trade.instrument.toUpperCase())?.[1];
  return symbolRight === "C" ? "Call" : symbolRight === "P" ? "Put" : "Unknown";
}

export function isSummarizedTick(trade: Pick<BiggestTrade, "raw">): boolean {
  return trade.raw?.summarized_tick === true;
}

export function tradeRetrievalTiming(trade: Pick<BiggestTrade, "observed_at" | "received_at">) {
  const observed = new Date(trade.observed_at);
  const retrieved = trade.received_at ? new Date(trade.received_at) : null;
  if (Number.isNaN(observed.valueOf()) || !retrieved || Number.isNaN(retrieved.valueOf())) return { retrieved: null, delayMilliseconds: null, delay: "Unavailable" };
  const delayMilliseconds = retrieved.valueOf() - observed.valueOf();
  if (delayMilliseconds < 0) return { retrieved, delayMilliseconds, delay: `${(Math.abs(delayMilliseconds) / 1000).toFixed(1)} seconds before observed (clock skew)` };
  const seconds = delayMilliseconds / 1000;
  const delay = seconds < 60 ? `${seconds.toFixed(1)} seconds` : seconds < 3600 ? `${Math.floor(seconds / 60)}m ${(seconds % 60).toFixed(1)}s` : `${Math.floor(seconds / 3600)}h ${Math.floor((seconds % 3600) / 60)}m ${(seconds % 60).toFixed(1)}s`;
  return { retrieved, delayMilliseconds, delay };
}

function TradeMetadata({ trade }: { trade: BiggestTrade }) {
  const timing = tradeRetrievalTiming(trade);
  return <details><summary>Trade metadata</summary><div className="trade-timing"><strong>Timing</strong><span>Observed: {new Date(trade.observed_at).toLocaleString()}</span><span>Retrieved: {timing.retrieved?.toLocaleString() ?? "Unavailable"}</span><span>Observed-to-retrieved delay: {timing.delay}</span></div><pre className="trade-metadata">{JSON.stringify({ provider: trade.raw, contract: trade.contract_metadata, feed: trade.feed_metadata }, null, 2)}</pre></details>;
}

export function BiggestTrades() {
  const [showSideHelp, setShowSideHelp] = useState(false);
  const [result, setResult] = useState<BiggestTradesResponse | null>(null);
  const [draft, setDraft] = useState<TradeFilters>(() => filterDraft(savedTradeFilters()));
  const [filters, setFilters] = useState<TradeFilters>(() => savedTradeFilters());
  const [page, setPage] = useState(() => Number(localStorage.getItem("whale-rider.trade-page") ?? 1));
  const [pageSize, setPageSize] = useState(() => Number(localStorage.getItem("whale-rider.trade-page-size") ?? 20));
  const [refresh, setRefresh] = useState(0);
  const [tickerInput, setTickerInput] = useState("");
  const [loading, setLoading] = useState(true);
  const [addingTicker, setAddingTicker] = useState(false);
  const [tickerChoiceOpen, setTickerChoiceOpen] = useState(false);
  const [watchSettings, setWatchSettings] = useState<WatchSettings | null>(null);
  const [optionLookup, setOptionLookup] = useState("");
  const [optionChoices, setOptionChoices] = useState<{ instrument_id: string; underlying: string; right?: string | null; expiry?: string | null; strike?: string | null }[]>([]);
  const [optionLookupBusy, setOptionLookupBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [filterError, setFilterError] = useState<string | null>(null);
  useEffect(() => { let cancelled = false; void localApi.watchSettings().then((value) => { if (!cancelled) setWatchSettings(value); }).catch(() => {}); return () => { cancelled = true; }; }, [refresh]);
  useEffect(() => { localStorage.setItem("whale-rider.trade-filters", JSON.stringify(filters)); localStorage.setItem("whale-rider.trade-page", String(page)); localStorage.setItem("whale-rider.trade-page-size", String(pageSize)); }, [filters, page, pageSize]);

  useEffect(() => {
    let cancelled = false;
    let timer: number | undefined;
    async function load(initial: boolean) {
      if (initial) setLoading(true);
      try {
        const next = await localApi.queryTrades({ ...filters, page, page_size: pageSize });
        if (!cancelled) {
          setResult(next); setError(null);
          if (page > Math.max(1, next.total_pages ?? 1)) setPage(Math.max(1, next.total_pages ?? 1));
        }
      } catch (reason) { if (!cancelled) setError(errorText(reason)); }
      finally {
        if (!cancelled) {
          setLoading(false);
          // Avoid moving results automatically while reviewing later pages.
          if (page === 1) timer = window.setTimeout(() => void load(false), 5000);
        }
      }
    }
    void load(true);
    return () => { cancelled = true; window.clearTimeout(timer); };
  }, [filters, page, pageSize, refresh]);

  function edit(key: keyof TradeFilters, value: string) { setDraft((current) => ({ ...current, [key]: value })); }
  function apply(event: React.FormEvent) {
    event.preventDefault();
    try { setFilters(appliedTradeFilters(draft)); setPage(1); setFilterError(null); }
    catch (reason) { setFilterError(errorText(reason)); }
  }
  function reset() { setDraft({ ...defaults }); setFilters({ ...defaults }); setPage(1); setFilterError(null); }

  async function addTicker(includeOptionChain = false) {
    const symbol = tickerInput.trim().toUpperCase();
    if (!/^[A-Z][A-Z.\- ]{0,11}$/.test(symbol)) { setError("Enter a US ticker using letters, dots, hyphens, or spaces."); return; }
    setAddingTicker(true);
    try {
      setTickerChoiceOpen(false);
      await localApi.addBiggestTradesTicker(symbol, includeOptionChain);
      setTickerInput(""); setDraft((current) => ({ ...current, ticker: symbol }));
      setFilters((current) => ({ ...current, ticker: symbol })); setPage(1);
    } catch (reason) { setError(errorText(reason)); }
    finally { setAddingTicker(false); }
  }
  async function lookupOptions() {
    const underlying = optionLookup.trim().toUpperCase();
    if (!/^[A-Z][A-Z.\- ]{0,11}$/.test(underlying)) { setError("Enter an underlying ticker before looking up options."); return; }
    setOptionLookupBusy(true);
    try { const result = await localApi.optionContracts(underlying); setOptionChoices(result.contracts.slice(0, 100)); if (!result.contracts.length) setError(`No listed options were returned for ${underlying}.`); } catch (reason) { setError(errorText(reason)); } finally { setOptionLookupBusy(false); }
  }

  const total = result?.total ?? 0;
  const pages = result?.total_pages ?? 0;
  const first = result?.trades.length ? ((result.page ?? 1) - 1) * (result.page_size ?? pageSize) + 1 : 0;
  const last = first ? first + (result?.trades.length ?? 0) - 1 : 0;
  return <article className="card biggest-trades">
    <div className="card-header"><div><h2>Biggest watched trades</h2><p>Search saved executions across watched stocks and options.</p></div><button className="quiet" onClick={() => setRefresh((value) => value + 1)} disabled={loading}>{loading ? "Loading..." : "Refresh"}</button></div>
    <details className="trade-watchlist-panel"><summary>Watched tickers and options</summary><div className="trade-watchlist"><label htmlFor="biggest-trade-ticker" className="ticker-label" title="Enter a stock ticker such as AAPL, or an option contract such as AAPL260619C00200000. Choose ticker only for stock ticks, or ticker + all option chains to discover every listed option.">Add ticker <span aria-hidden="true">ⓘ</span></label><input id="biggest-trade-ticker" className="text-input" placeholder="e.g. AAPL" value={tickerInput} onChange={(event) => setTickerInput(event.target.value)} disabled={addingTicker} /><button className="quiet" type="button" onClick={() => setTickerChoiceOpen(true)} disabled={addingTicker}>{addingTicker ? "Adding..." : "Add to watchlist"}</button>{tickerChoiceOpen && <div className="ticker-choice" role="dialog" aria-label="Choose ticker watch scope"><strong>What should be watched for {tickerInput.trim().toUpperCase()}?</strong><button className="quiet" type="button" onClick={() => void addTicker(false)}>Ticker only</button><button className="primary" type="button" onClick={() => void addTicker(true)}>Ticker + all option chains</button><button className="quiet" type="button" onClick={() => setTickerChoiceOpen(false)}>Cancel</button></div>}</div><div className="overview-watchlist" aria-label="Currently watched instruments"><strong>Currently watched</strong><span>Stocks: {watchSettings?.stock_symbols.join(", ") || "None"}</span><span>All option chains: {watchSettings?.option_chains.join(", ") || "None"}</span><span>Specific options: {watchSettings?.option_contracts.map((item) => item.instrument_id).join(", ") || "None"}</span></div></details>
    <div className="option-lookup"><label htmlFor="overview-option-lookup">Option lookup</label><input id="overview-option-lookup" className="text-input" placeholder="Underlying, e.g. GME" value={optionLookup} onChange={(event) => setOptionLookup(event.target.value)} /><button className="quiet" type="button" onClick={() => void lookupOptions()} disabled={optionLookupBusy}>{optionLookupBusy ? "Looking up..." : "Lookup options"}</button>{optionChoices.length > 0 && <div className="option-lookup-results">{optionChoices.map((choice) => <button type="button" className={`chain-contract ${choice.right === "PUT" ? "put" : "call"}`} key={choice.instrument_id} onClick={() => { setTickerInput(choice.instrument_id); setOptionChoices([]); }}><strong>{choice.instrument_id}</strong><span>{choice.expiry ?? ""} {choice.right ?? ""} {choice.strike ?? ""}</span></button>)}</div>}</div>
    <details className="trade-filter-panel"><summary>Trade filters</summary><form className="trade-search" onSubmit={apply}>
      <div className="trade-search-grid">
        <label>Watched ticker<select value={draft.ticker} onChange={(event) => edit("ticker", event.target.value)}><option value="">All watched tickers</option>{result?.watched_tickers.map((symbol) => <option key={symbol} value={symbol}>{symbol}</option>)}</select></label>
        <label>Asset<select value={draft.asset_type} onChange={(event) => edit("asset_type", event.target.value)}><option value="">Stocks &amp; options</option><option value="stock">Stocks</option><option value="option">Options</option></select></label>
        <label className="trade-instrument-field">Exact instrument <span className="field-help" title="Stock example: AAPL. Option example: AAPL260619C00200000 (underlying + YYMMDD + C/P + 8-digit strike).">ⓘ</span><input placeholder="AAPL or AAPL260619C00200000" value={draft.instrument} onChange={(event) => edit("instrument", event.target.value)} /></label>
        <label>Minimum size<input type="number" min="0" step="any" placeholder="Any" value={draft.min_size} onChange={(event) => edit("min_size", event.target.value)} /></label>
        <label>Maximum size<input type="number" min="0" step="any" placeholder="Any" value={draft.max_size} onChange={(event) => edit("max_size", event.target.value)} /></label>
        <label>Minimum notional ($)<input type="number" min="0" step="any" placeholder="Any" value={draft.min_notional} onChange={(event) => edit("min_notional", event.target.value)} /></label>
        <label>Maximum notional ($)<input type="number" min="0" step="any" placeholder="Any" value={draft.max_notional} onChange={(event) => edit("max_notional", event.target.value)} /></label>
        <label className="trade-time-field">Observed from (local)<input type="datetime-local" step="1" value={draft.observed_from} onChange={(event) => edit("observed_from", event.target.value)} /></label>
        <label className="trade-time-field">Observed to (local)<input type="datetime-local" step="1" value={draft.observed_to} onChange={(event) => edit("observed_to", event.target.value)} /></label>
        <label>Sort by<select value={draft.sort_by} onChange={(event) => edit("sort_by", event.target.value)}><option value="notional">Notional</option><option value="size">Size</option><option value="observed_at">Observed time</option><option value="price">Price</option></select></label>
        <label>Sort direction<select value={draft.sort_order} onChange={(event) => edit("sort_order", event.target.value)}><option value="desc">Highest / newest first</option><option value="asc">Lowest / oldest first</option></select></label>
      </div>
      <p className="trade-search-note">Size is shares for stocks and contracts for options. Observation times use your local timezone.</p>
      <div className="trade-search-actions"><button className="primary" type="submit" disabled={loading}>Apply filters</button><button className="quiet" type="button" onClick={reset}>Reset filters</button><a className="quiet csv-download" href={localApi.tradesCsvUrl(filters)} download aria-disabled={loading || !!error || !result} onClick={(event) => { if (loading || error || !result) event.preventDefault(); }}>Download matching CSV</a></div>
      <p className="trade-search-note">CSV includes all pages matching the applied filters and sort order, with trade metadata.</p>
      {filterError && <p role="alert">{filterError}</p>}
    </form></details>
    {error && <p className="empty-flow" role="alert">Could not refresh trades: {error}</p>}
    <div className="trade-pagination"><span aria-live="polite">{loading ? "Loading trades..." : `${first}-${last} of ${total} matching trades`}</span><label>Rows per page<select value={pageSize} onChange={(event) => { setPageSize(Number(event.target.value)); setPage(1); }} disabled={loading}><option value="20">20</option><option value="50">50</option><option value="100">100</option></select></label><button className="quiet" disabled={loading || page <= 1} onClick={() => setPage((value) => value - 1)}>Previous</button><span>Page {page} of {Math.max(1, pages)}</span><button className="quiet" disabled={loading || page >= pages} onClick={() => setPage((value) => value + 1)}>Next</button></div>
    {showSideHelp && <aside id="trade-side-help" className="trade-side-help" aria-label="Side code help">
      <strong>About Webull side codes</strong>
      <p>This table displays B as Buy, S as Sell, and N as Neutral. These are side interpretations, not proof of a trader?s intent or whether a position was opened or closed. Webull?s tick reference lists B, S, G, L, and N without defining their meanings.</p>
      <p><strong>G ? possibly Bunched Sold Trade (unconfirmed):</strong> In equity sale-condition codes, this refers to a bunched execution reported out of sequence. It may combine multiple smaller executions into one reported print.</p>
      <p><strong>L ? possibly Sold Last (unconfirmed):</strong> In equity sale-condition codes, this describes a late or out-of-sequence report of an earlier execution.</p>
      <p>These G/L interpretations are speculation for Webull?s <code>side</code> field, especially for options. The equity condition-code system also uses B for Bunched Trade, S for Split Trade, and N for Next Day, so its definitions cannot safely be mixed with side labels. G/L remain ?Unknown? in this table. Neither code establishes that a trade is multi-leg.</p>
      <p>Missing or unrecognized codes display as Unknown; the original code is preserved in trade metadata and shown on hover over the Side cell.</p>
      <p>References: <a href="https://developer.webull.com/apis/docs/reference/option-tick/" target="_blank" rel="noreferrer">Webull option ticks</a> ? <a href="https://www.nyse.com/publicdocs/nyse/data/Daily_TAQ_Client_Spec_v3.3c.pdf" target="_blank" rel="noreferrer">NYSE equity sale conditions</a></p>
      <button type="button" className="quiet" onClick={() => setShowSideHelp(false)}>Close side help</button>
    </aside>}
    {result?.trades.length ? <div className="table-scroll" role="region" aria-label="Biggest watched trades; scroll horizontally for all columns" tabIndex={0} aria-busy={loading}><table className="trade-table"><thead><tr><th>Ticker</th><th>Instrument</th><th>Asset</th><th>Side <button type="button" className="side-help-toggle" aria-label="Help with side codes" aria-expanded={showSideHelp} aria-controls="trade-side-help" onClick={() => setShowSideHelp((value) => !value)}>?</button></th><th>Option type</th><th>Size &times; price</th><th>Notional</th><th>Observed</th></tr></thead><tbody>{result.trades.map((trade) => <tr key={trade.id}><td><strong>{trade.ticker}</strong></td><td>{trade.instrument}{isSummarizedTick(trade) && <span className="badge summarized-tick">Summarized tick</span>}<TradeMetadata trade={trade} /></td><td><span className={`badge badge-${trade.asset_type === "stock" ? "good" : "warn"}`}>{trade.asset_type}</span></td><td title={typeof trade.raw?.side === "string" ? `Webull side: ${trade.raw.side}` : "Side not supplied"}>{tradeSide(trade)}</td><td><span className={`badge option-type-${optionType(trade).toLowerCase()}`}>{optionType(trade)}</span></td><td>{trade.quantity ?? "-"} &times; {trade.price ?? "-"}</td><td><strong>{trade.notional !== null && Number.isFinite(Number(trade.notional)) ? Number(trade.notional).toLocaleString("en-US", { style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: 2 }) : "?"}</strong></td><td>{new Date(trade.observed_at).toLocaleString()}</td></tr>)}</tbody></table></div> : !loading && !error && <p className="empty-flow">No saved trades match these filters.</p>}
    <footer>{page === 1 ? "First page refreshes every five seconds." : "Automatic refresh is paused while viewing later pages."}</footer>
  </article>;
}

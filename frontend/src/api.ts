export type ApiConnectionState = "healthy" | "degraded" | "unavailable";

export interface CapabilityValue {
  state: "verified" | "unavailable" | "unknown";
  code?: string | null;
}

export interface LocalApiStatus {
  mode: "live";
  generatedAt: string;
  connections: Array<{ name: string; detail: string; state: ApiConnectionState }>;
}

export interface ApiFallback {
  mode: "fallback";
  reason: string;
}

export type ApiStatus = LocalApiStatus | ApiFallback;
export type FetchLike = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;

const DEFAULT_API_BASE = "/api/v1";

declare global {
  interface Window {
    __WHALE_RIDER_API_BASE__?: string;
  }
}

function configuredApiBase(): string | undefined {
  return typeof window === "undefined" ? undefined : window.__WHALE_RIDER_API_BASE__;
}

export function localApiBase(value: string | undefined = configuredApiBase()): string {
  const base = (value || DEFAULT_API_BASE).trim();
  if (!base.startsWith("/") || base.startsWith("//") || base.includes("://") || base.includes("\\")) {
    throw new Error("The local API base must be a same-origin absolute path.");
  }
  return base.replace(/\/+$/, "") || DEFAULT_API_BASE;
}

async function json(fetcher: FetchLike, path: string): Promise<unknown> {
  const response = await fetcher(path, {
    method: "GET",
    headers: { Accept: "application/json" },
    credentials: "same-origin",
  });
  if (!response.ok) throw new Error(`Local API returned HTTP ${response.status}.`);
  return response.json();
}

function healthState(value: unknown): ApiConnectionState {
  return value === "ok" ? "healthy" : value === "degraded" ? "degraded" : "unavailable";
}

function capabilityState(value: unknown): ApiConnectionState {
  return value === "verified" ? "healthy" : value === "unavailable" ? "unavailable" : "degraded";
}

function readCapabilities(body: unknown): Record<string, CapabilityValue> {
  if (!body || typeof body !== "object" || !("capabilities" in body)) throw new Error("Local API returned an invalid capability response.");
  const values = (body as { capabilities: unknown }).capabilities;
  if (!values || typeof values !== "object") throw new Error("Local API returned invalid capabilities.");
  return values as Record<string, CapabilityValue>;
}

export async function loadLocalApiStatus(fetcher: FetchLike = fetch, base = localApiBase()): Promise<ApiStatus> {
  try {
    const [healthBody, capabilityBody] = await Promise.all([json(fetcher, `${base}/health`), json(fetcher, `${base}/capabilities`)]);
    const health = healthBody as { status?: unknown; database?: unknown };
    const capabilities = readCapabilities(capabilityBody);
    const capabilityConnection = (name: string, key: string) => {
      const value = capabilities[key];
      return { name, detail: value?.code ? String(value.code) : value ? `Capability ${value.state}` : "Capability not reported", state: capabilityState(value?.state) };
    };
    return {
      mode: "live",
      generatedAt: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }),
      connections: [
        { name: "Local service", detail: health.database === "ready" ? "SQLite ready" : "Database unavailable", state: healthState(health.status) },
        capabilityConnection("Webull authentication", "authentication"),
        capabilityConnection("Stock coverage", "stock_snapshot"),
        capabilityConnection("Option coverage", "option_snapshot"),
      ],
    };
  } catch (error) {
    return { mode: "fallback", reason: error instanceof Error ? error.message : "Local API is unavailable." };
  }
}

export interface PositionRecord { instrument_id: string; underlying: string; asset_type: string; quantity: string }
export interface PositionSnapshot { account_id: string; version: number; source: string; complete: boolean; positions: PositionRecord[] }
export interface ExposureItem { underlying: string; known_delta_shares: string; gross_known_delta_shares: string; net_delta_dollars: string | null; gross_delta_dollars: string | null; is_complete: boolean; unknown_instrument_ids: string[] }
export interface ExposureReport { snapshot_version: number; is_complete: boolean; by_underlying: ExposureItem[] }
export interface ImportDraft { import_id: string; account_id: string; expected_position_version: number; status: "review_required" | "ready_for_commit"; row_count: number }
export interface SuggestionCandidate { id: string; action: string; snapshot_version: number; instrument_id?: string; side?: string; quantity?: string }
export interface SuggestionsResponse { status: string; reason?: string; snapshot_version: number; candidates: SuggestionCandidate[] }
export interface RuleDryRun { mode: "dry_run"; code: string; triggered: boolean; notional: string | null; enrichment_only: boolean }
export interface ProbeCapability { state: "verified" | "unavailable" | "unknown"; code: string | null; httpStatus: number | null }
export interface CapabilityProbeReport { source: "operator_probe" | "local_fallback"; capabilities: Record<string, ProbeCapability>; optionSnapshotSymbol: string | null }
export interface FeedActivity {
  state: "healthy" | "degraded" | "unavailable" | "unknown";
  lastEventAt: string | null;
  freshnessSeconds: number | null;
  reconnects: number | null;
  duplicates: number | null;
  gaps: number | null;
  /** A provider-reported symbol, retained only after strict client-side validation. */
  invalidSymbol: string | null;
  requestedContracts?: number | null;
  polledContracts?: number | null;
  effectiveCycleSeconds?: number | null;
  oldestContract?: string | null;
  oldestSuccessAgeSeconds?: number | null;
  unpolledContracts?: number | null;
  failedContracts?: number | null;
  requestsLastMinute?: number | null;
  stalledWorkers?: number | null;
  completedSweeps?: number | null;
  sweepRemainingContracts?: number | null;
  lastSweepSeconds?: number | null;
  currentSweepElapsedSeconds?: number | null;
  coverageWarning?: string | null;
}
export interface IngestionStatus {
  historyDescription?: string;
  historyPending?: number;
  historyPendingChains?: string[];
  configurationError?: string | null;
  chainErrors?: Record<string, string>;
  state: "running" | "stopped" | "unknown";
  stockSymbolCount: number;
  optionContractCount: number;
  startedAt: string | null;
  stoppedAt: string | null;
  stock: FeedActivity;
  options: FeedActivity;
}
export interface BiggestTrade {
  raw?: Record<string, unknown>;
  feed_metadata?: Record<string, unknown>;
  contract_metadata?: Record<string, unknown>;
  id: string; ticker: string; instrument: string; asset_type: "stock" | "option";
  quantity: string | null; price: string | null; notional: string | null; observed_at: string; received_at?: string | null; source_mode: string;
}
export interface BiggestTradesResponse { watched_tickers: string[]; ticker: string | null; asset_type: "stock" | "option" | null; trades: BiggestTrade[]; page?: number; page_size?: number; total?: number; total_pages?: number }
export interface TradeFilters {
  ticker?: string; asset_type?: "" | "stock" | "option"; instrument?: string;
  min_size?: string; max_size?: string; min_notional?: string; max_notional?: string;
  observed_from?: string; observed_to?: string;
  sort_by?: "notional" | "size" | "observed_at" | "price"; sort_order?: "asc" | "desc";
  page?: number; page_size?: number;
}

export function tradeQueryString(filters: TradeFilters, includePage = true): string {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(filters)) {
    if (value === undefined || value === "" || (!includePage && (key === "page" || key === "page_size"))) continue;
    query.set(key, String(value));
  }
  return query.size ? `?${query.toString()}` : "";
}
export interface OptionContractInput { instrument_id: string; underlying: string }
export interface WatchSettings { stock_symbols: string[]; option_contracts: OptionContractInput[]; option_chains: string[] }
export interface OptionContractChoice { instrument_id: string; underlying: string; expiry: string | null; right: string | null; strike: string | null }
export interface AlertRuleView { rule_id: string; revision: number; state: string; paused_until: string | null; rule: Record<string, unknown> }
export interface NotificationHistoryItem { notification_id: string; kind: string; destination_id: string; text: string; created_at: string; state: string; attempts: number; external_message_id: string | null; last_error: string | null }
export interface OpenInterestPoint { instrument: string; underlying: string; sample_date: string; open_interest: number; quote_time: string | null; received_at: string }
export interface OpenInterestContract { instrument: string; underlying: string; expiry: string | null; right: string | null; strike: string | null; latest_open_interest: number | null; open_interest_change: number | null; latest_sample_date: string | null }

async function requestJson<T>(path: string, method: "GET" | "POST" | "PATCH" | "PUT" | "DELETE", body?: object, fetcher: FetchLike = fetch, base = localApiBase()): Promise<T> {
  const response = await fetcher(`${base}${path}`, { method, credentials: "same-origin", headers: { Accept: "application/json", ...(body ? { "Content-Type": "application/json" } : {}) }, body: body ? JSON.stringify(body) : undefined });
  const raw = await response.text();
  let payload: unknown = null;
  try { payload = raw ? JSON.parse(raw) : null; } catch { payload = raw; }
  if (!response.ok) {
    const message = apiErrorMessage(payload, response.status);
    throw new Error(message);
  }
  return payload as T;
}
function apiErrorMessage(payload: unknown, status: number): string {
  const detail = payload && typeof payload === "object" && "detail" in payload ? (payload as { detail: unknown }).detail : payload;
  if (detail && typeof detail === "object" && "message" in detail) return String((detail as { message: unknown }).message);
  if (typeof detail === "string" && detail) return detail;
  return `HTTP ${status}`;
}
async function reviseRule<T>(ruleId: string, revision: number, body: object, fetcher: FetchLike = fetch, base = localApiBase()): Promise<T> {
  const response = await fetcher(`${base}/rules/${encodeURIComponent(ruleId)}`, { method: "PATCH", credentials: "same-origin", headers: { Accept: "application/json", "Content-Type": "application/json", "If-Match": String(revision) }, body: JSON.stringify(body) });
  const raw = response.status === 204 ? "" : await response.text();
  let payload: unknown = null;
  try { payload = raw ? JSON.parse(raw) : null; } catch { payload = raw; }
  if (!response.ok) throw new Error(apiErrorMessage(payload, response.status));
  return payload as T;
}

export const localApi = {
  queryTrades: (filters: TradeFilters, fetcher: FetchLike = fetch, base = localApiBase()) => requestJson<BiggestTradesResponse>(`/market/biggest-trades${tradeQueryString(filters)}`, "GET", undefined, fetcher, base),
  tradesCsvUrl: (filters: TradeFilters, base = localApiBase()) => `${base}/market/trades.csv${tradeQueryString(filters, false)}`,
  watchSettings: () => requestJson<WatchSettings>("/settings/watchlist", "GET"),
  saveWatchSettings: (body: WatchSettings) => requestJson<WatchSettings>("/settings/watchlist", "PUT", body),
  simulateRule: (body: object) => requestJson<RuleDryRun>("/rules/simulate", "POST", body),
  testNotification: () => requestJson<{ delivered: boolean; message_id?: number }>("/notifications/test", "POST", {}),
  notificationSettings: () => requestJson<{ enabled: boolean; oi_top_movers: number }>("/notifications/settings", "GET"),
  saveNotificationSettings: (enabled: boolean, oiTopMovers?: number) => requestJson<{ enabled: boolean; oi_top_movers: number }>("/notifications/settings", "PUT", { enabled, ...(oiTopMovers === undefined ? {} : { oi_top_movers: oiTopMovers }) }),
  notificationHistory: () => requestJson<NotificationHistoryItem[]>("/notifications/history", "GET"),
  openInterestOptions: () => requestJson<{ options: string[]; contracts: OpenInterestContract[] }>("/market/open-interest/options", "GET"),
  openInterestHistory: (instrument: string) => requestJson<{ instrument: string; history: OpenInterestPoint[] }>(`/market/open-interest/history?instrument=${encodeURIComponent(instrument)}`, "GET"),
  listRules: () => requestJson<AlertRuleView[]>("/rules", "GET"),
  createRule: (body: object) => requestJson<AlertRuleView>("/rules", "POST", body),
  reviseRule: (ruleId: string, revision: number, body: object) => reviseRule<AlertRuleView>(ruleId, revision, body),
  pauseRule: (ruleId: string, until?: string | null) => requestJson<AlertRuleView>(`/rules/${encodeURIComponent(ruleId)}/pause`, "POST", until === undefined ? {} : { until }),
  resumeRule: (ruleId: string) => requestJson<AlertRuleView>(`/rules/${encodeURIComponent(ruleId)}/resume`, "POST", {}),
  archiveRule: (ruleId: string) => requestJson<AlertRuleView>(`/rules/${encodeURIComponent(ruleId)}/archive`, "POST"),
  deleteRule: (ruleId: string) => requestJson<unknown>(`/rules/${encodeURIComponent(ruleId)}`, "DELETE"),
  createImport: (body: object) => requestJson<ImportDraft>("/imports", "POST", body),
  updateImport: (id: string, body: object) => requestJson<ImportDraft>(`/imports/${encodeURIComponent(id)}/rows`, "PATCH", body),
  commitImport: (id: string) => requestJson<PositionSnapshot>(`/imports/${encodeURIComponent(id)}/commit`, "POST", {}),
  positions: (accountId: string) => requestJson<PositionSnapshot>(`/positions/${encodeURIComponent(accountId)}`, "GET"),
  exposure: (accountId: string) => requestJson<ExposureReport>(`/positions/${encodeURIComponent(accountId)}/exposure`, "GET"),
  suggestions: (accountId: string) => requestJson<SuggestionsResponse>("/suggestions", "POST", { account_id: accountId }),
  probeCapabilities: (fetcher: FetchLike = fetch, base = localApiBase()) => probeCapabilities(fetcher, base),
  ingestionStatus: (fetcher: FetchLike = fetch, base = localApiBase()) => ingestionStatus(fetcher, base),
  startIngestion: (stockSymbols: string[], optionContracts: OptionContractInput[] = [], fetcher: FetchLike = fetch, base = localApiBase()) => ingestionAction("/ingestion/start", { stock_symbols: stockSymbols, option_contracts: optionContracts }, fetcher, base),
  stopIngestion: (fetcher: FetchLike = fetch, base = localApiBase()) => ingestionAction("/ingestion/stop", undefined, fetcher, base),
  biggestTrades: (ticker?: string, assetType?: "stock" | "option", fetcher: FetchLike = fetch, base = localApiBase()) => {
    const query = new URLSearchParams(); if (ticker) query.set("ticker", ticker); if (assetType) query.set("asset_type", assetType);
    return requestJson<BiggestTradesResponse>(`/market/biggest-trades${query.size ? `?${query.toString()}` : ""}`, "GET", undefined, fetcher, base);
  },
  addBiggestTradesTicker: (ticker: string, includeOptionChainOrFetcher: boolean | FetchLike = false, fetcherOrBase: FetchLike | string = fetch, base = localApiBase()) => {
    const includeOptionChain = typeof includeOptionChainOrFetcher === "boolean" ? includeOptionChainOrFetcher : false;
    const requestFetcher = typeof includeOptionChainOrFetcher === "function" ? includeOptionChainOrFetcher : fetch;
    const requestBase = typeof includeOptionChainOrFetcher === "function" && typeof fetcherOrBase === "string" ? fetcherOrBase : base;
    const body = includeOptionChain ? { ticker, include_option_chain: true } : { ticker };
    return requestJson<BiggestTradesResponse>("/market/biggest-trades/watchlist", "POST", body, requestFetcher, requestBase);
  },
  optionExpirations: (underlying: string, fetcher: FetchLike = fetch, base = localApiBase()) => requestJson<{ underlying: string; expirations: string[] }>(`/option-expirations?underlying=${encodeURIComponent(underlying)}`, "GET", undefined, fetcher, base),
  optionContracts: (underlying: string, fetcher: FetchLike = fetch, base = localApiBase()) => requestJson<{ underlying: string; contracts: OptionContractChoice[] }>(`/option-contracts?underlying=${encodeURIComponent(underlying)}`, "GET", undefined, fetcher, base),
  optionContractsForExpiry: (underlying: string, expiry: string, fetcher: FetchLike = fetch, base = localApiBase()) => requestJson<{ underlying: string; contracts: OptionContractChoice[] }>(`/option-contracts?underlying=${encodeURIComponent(underlying)}&expiry=${encodeURIComponent(expiry)}`, "GET", undefined, fetcher, base),
  searchInstruments: (query: string) => requestJson<{ instruments: { symbol: string; name: string; sub_category: string; status?: string }[]; updated_at: string }>(`/instruments/search?q=${encodeURIComponent(query)}`, "GET"),
  refreshInstruments: () => requestJson<{ count: number; updated_at: string }>("/instruments/refresh", "POST", {}),
};

function safeCapability(value: unknown): ProbeCapability {
  if (!value || typeof value !== "object") return { state: "unknown", code: "UNREPORTED", httpStatus: null };
  const record = value as Record<string, unknown>;
  const state = record.state === "verified" || record.state === "unavailable" || record.state === "unknown" ? record.state : "unknown";
  const code = typeof record.code === "string" && /^[A-Z0-9_]{1,80}$/.test(record.code) ? record.code : null;
  const httpStatus = typeof record.http_status === "number" && Number.isInteger(record.http_status) && record.http_status >= 100 && record.http_status <= 599 ? record.http_status : null;
  return { state, code, httpStatus };
}

function safeOptionSymbol(value: unknown): string | null {
  return typeof value === "string" && /^[A-Z0-9._-]{1,64}$/.test(value) ? value : null;
}

export async function probeCapabilities(fetcher: FetchLike = fetch, base = localApiBase()): Promise<CapabilityProbeReport> {
  let response: Response;
  try {
    response = await fetcher(`${base}/capabilities/probe`, { method: "POST", credentials: "same-origin", headers: { Accept: "application/json" } });
  } catch {
    throw new Error("Capability probe is unavailable.");
  }
  if (!response.ok) throw new Error(`Capability probe returned HTTP ${response.status}.`);
  let body: unknown;
  try { body = await response.json(); } catch { throw new Error("Capability probe returned invalid JSON."); }
  if (!body || typeof body !== "object" || !("capabilities" in body) || !(body as { capabilities: unknown }).capabilities || typeof (body as { capabilities: unknown }).capabilities !== "object") throw new Error("Capability probe returned an invalid report.");
  const raw = (body as { capabilities: Record<string, unknown> }).capabilities;
  const capabilities: Record<string, ProbeCapability> = {};
  for (const key of ["authentication", "account_read", "stock_snapshot", "option_snapshot"]) capabilities[key] = safeCapability(raw[key]);
  const option = capabilities.option_snapshot;
  const rawSymbol = (body as { option_snapshot_symbol?: unknown }).option_snapshot_symbol;
  return {
    source: (body as { source?: unknown }).source === "operator_probe" ? "operator_probe" : "local_fallback",
    capabilities,
    optionSnapshotSymbol: option?.code === "INVALID_SYMBOL" ? safeOptionSymbol(rawSymbol) : null,
  };
}

function safeTimestamp(value: unknown): string | null { return typeof value === "string" && /^\d{4}-\d{2}-\d{2}T/.test(value) && value.length <= 40 ? value : null; }
function safeMarketSymbol(value: unknown): string | null {
  // Symbols and Webull option IDs are identifiers, not provider messages.  Do
  // not surface arbitrary error content in the settings screen.
  return typeof value === "string" && /^[A-Z0-9.\-]{1,80}$/.test(value) ? value : null;
}
function safeFeedActivity(value: unknown): FeedActivity {
  const raw = value && typeof value === "object" ? value as Record<string, unknown> : {};
  const state = raw.state === "healthy" || raw.state === "degraded" || raw.state === "unavailable" ? raw.state : "unknown";
  const number = (item: unknown) => typeof item === "number" && Number.isFinite(item) && item >= 0 ? item : null;
  const activity: FeedActivity = {
    state,
    lastEventAt: safeTimestamp(raw.last_event_at ?? raw.lastEventAt),
    freshnessSeconds: number(raw.freshness_seconds ?? raw.freshnessSeconds),
    reconnects: number(raw.reconnects), duplicates: number(raw.duplicates), gaps: number(raw.gaps),
    invalidSymbol: safeMarketSymbol(raw.invalid_symbol ?? raw.invalidSymbol),
  };
  const requestedContracts = number(raw.requested_contracts ?? raw.requestedContracts);
  const polledContracts = number(raw.polled_contracts ?? raw.polledContracts);
  const effectiveCycleSeconds = number(raw.effective_cycle_seconds ?? raw.effectiveCycleSeconds);
  if (requestedContracts !== null) activity.requestedContracts = requestedContracts;
  if (polledContracts !== null) activity.polledContracts = polledContracts;
  if (effectiveCycleSeconds !== null) activity.effectiveCycleSeconds = effectiveCycleSeconds;
  if ("coverage_warning" in raw) {
    activity.oldestContract = safeMarketSymbol(raw.oldest_contract);
    activity.oldestSuccessAgeSeconds = number(raw.oldest_success_age_seconds);
    activity.unpolledContracts = number(raw.unpolled_contracts);
    activity.failedContracts = number(raw.failed_contracts);
    activity.requestsLastMinute = number(raw.requests_last_minute);
    activity.stalledWorkers = number(raw.stalled_workers);
    activity.completedSweeps = number(raw.completed_sweeps);
    activity.sweepRemainingContracts = number(raw.sweep_remaining_contracts);
    activity.lastSweepSeconds = number(raw.last_sweep_seconds);
    activity.currentSweepElapsedSeconds = number(raw.current_sweep_elapsed_seconds);
    activity.coverageWarning = typeof raw.coverage_warning === "string" ? raw.coverage_warning : null;
  }
  return activity;
}
function safeIngestionStatus(value: unknown): IngestionStatus {
  if (!value || typeof value !== "object") throw new Error("Ingestion returned an invalid status.");
  const raw = value as Record<string, unknown>;
  const count = (item: unknown) => Array.isArray(item) ? item.length : 0;
  const history = raw.startup_history as { description?: string; pending_instruments?: number; pending_chains?: string[] } | undefined;
  return {
    ...(raw.managed_by === "backend" ? {
      historyDescription: history?.description,
      historyPending: history?.pending_instruments,
      historyPendingChains: history?.pending_chains,
      configurationError: typeof raw.configuration_error === "string" ? raw.configuration_error : null,
      chainErrors: raw.chain_errors as Record<string, string> | undefined,
    } : {}),
    state: raw.state === "running" || raw.state === "stopped" ? raw.state : "unknown",
    stockSymbolCount: count(raw.stock_symbols), optionContractCount: count(raw.option_contracts),
    startedAt: safeTimestamp(raw.started_at), stoppedAt: safeTimestamp(raw.stopped_at),
    stock: safeFeedActivity(raw.stock ?? raw.last_stock), options: safeFeedActivity(raw.options ?? raw.last_options),
  };
}
async function ingestionAction(path: string, body: object | undefined, fetcher: FetchLike, base: string): Promise<IngestionStatus> {
  let response: Response;
  try { response = await fetcher(`${base}${path}`, { method: "POST", credentials: "same-origin", headers: { Accept: "application/json", ...(body ? { "Content-Type": "application/json" } : {}) }, body: body ? JSON.stringify(body) : undefined }); } catch { throw new Error("Ingestion control is unavailable."); }
  if (!response.ok) throw new Error(`Ingestion control returned HTTP ${response.status}.`);
  try { return safeIngestionStatus(await response.json()); } catch (error) { if (error instanceof Error) throw error; throw new Error("Ingestion returned an invalid status."); }
}
export async function ingestionStatus(fetcher: FetchLike = fetch, base = localApiBase()): Promise<IngestionStatus> {
  let response: Response;
  try { response = await fetcher(`${base}/ingestion/status`, { method: "GET", credentials: "same-origin", headers: { Accept: "application/json" } }); } catch { throw new Error("Ingestion status is unavailable."); }
  if (!response.ok) throw new Error(`Ingestion status returned HTTP ${response.status}.`);
  try { return safeIngestionStatus(await response.json()); } catch (error) { if (error instanceof Error) throw error; throw new Error("Ingestion returned an invalid status."); }
}

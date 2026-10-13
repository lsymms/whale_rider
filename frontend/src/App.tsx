import { useEffect, useState } from "react";
import { BiggestTrades } from "./BiggestTrades";
import { OpenInterest } from "./OpenInterest";
import {
  loadLocalApiStatus,
  localApi,
  type ApiStatus,
  type CapabilityProbeReport,
  type ExposureReport,
  type ImportDraft,
  type IngestionStatus,
  type BiggestTradesResponse,
  type BiggestTrade,
  type OptionContractChoice,
  type OptionContractInput,
  type PositionSnapshot,
  type SuggestionsResponse,
  type AlertRuleView,
  type NotificationHistoryItem,
  type WatchSettings,
} from "./api";
import { capabilityRows } from "./capabilityView";
import { feedRows, ingestionRows } from "./ingestionView";
import { mockDashboard, type ConnectionStatus, type FlowEvent } from "./mock";

type Page = "Overview" | "Open interest" | "Alert rules" | "Alert log" | "Positions" | "Suggestions" | "Settings";
type Notice = { tone: "good" | "warn" | "bad"; text: string } | null;

const pages: Page[] = ["Overview", "Open interest", "Alert rules", "Alert log", "Positions", "Suggestions", "Settings"];
const accountId = "demo";
const errorText = (error: unknown) => error instanceof Error ? error.message : "The local API request failed.";

function sortedChain(contracts: OptionContractChoice[]) {
  return [...contracts].sort((left, right) => {
    const expiry = (left.expiry ?? "9999-12-31").localeCompare(right.expiry ?? "9999-12-31");
    if (expiry) return expiry;
    const strike = (Number.parseFloat(left.strike ?? "Infinity") || Infinity) - (Number.parseFloat(right.strike ?? "Infinity") || Infinity);
    return strike || left.instrument_id.localeCompare(right.instrument_id);
  });
}

function OptionChain({ expirations, contractsByExpiry, expanded, loadingExpiry, disabled, select, toggle }: { expirations: string[]; contractsByExpiry: Record<string, OptionContractChoice[] | undefined>; expanded: Set<string>; loadingExpiry: string | null; disabled: boolean; select: (choice: OptionContractChoice) => void; toggle: (expiry: string) => void }) {
  if (!expirations.length) return null;

  return <div className="option-chain" aria-label="Listed Webull option chain">{expirations.map((expiry) => {
    const isExpanded = expanded.has(expiry);
    const rows = [...(contractsByExpiry[expiry] ?? [])].sort((left, right) => {
      const strike = (Number.parseFloat(left.strike ?? "Infinity") || Infinity) - (Number.parseFloat(right.strike ?? "Infinity") || Infinity);
      return strike || left.instrument_id.localeCompare(right.instrument_id);
    });
    const isLoading = loadingExpiry === expiry;
    const calls = new Map(rows.filter((item) => item.right === "CALL").map((item) => [item.strike ?? item.instrument_id, item]));
    const puts = new Map(rows.filter((item) => item.right === "PUT").map((item) => [item.strike ?? item.instrument_id, item]));
    const strikes = [...new Set([...calls.keys(), ...puts.keys()])].sort((left, right) => (Number.parseFloat(left) || Infinity) - (Number.parseFloat(right) || Infinity));
    return <section className="chain-expiry" key={expiry}>
      <h3><button className="chain-expiry-toggle" type="button" aria-expanded={isExpanded} disabled={disabled || loadingExpiry !== null} onClick={() => toggle(expiry)}><span>{expiry}</span><span>{isLoading ? "Loading..." : isExpanded ? "Collapse" : "Expand"}</span></button></h3>
      {isExpanded && (isLoading ? <p className="chain-loading">Loading listed contracts...</p> : <div className="chain-table"><div className="chain-table-header"><span>Call</span><span>Strike</span><span>Put</span></div>{strikes.map((strike) => { const call = calls.get(strike); const put = puts.get(strike); return <div className="chain-table-row" key={strike}><div className="chain-side call">{call && <><span><strong>{call.instrument_id}</strong><small>Call expiring {expiry}</small></span><button type="button" disabled={disabled} aria-label={`Add call ${call.instrument_id}`} onClick={() => select(call)}>+</button></>}</div><strong className="chain-strike">{Number.parseFloat(strike).toFixed(2)}</strong><div className="chain-side put">{put && <><button type="button" disabled={disabled} aria-label={`Add put ${put.instrument_id}`} onClick={() => select(put)}>+</button><span><strong>{put.instrument_id}</strong><small>Put expiring {expiry}</small></span></>}</div></div>; })}</div>)}
    </section>;
  })}</div>;
}

function LegacyOptionChain({ contracts, disabled, select }: { contracts: OptionContractChoice[]; disabled: boolean; select: (choice: OptionContractChoice) => void }) {
  const byExpiry = new Map<string, OptionContractChoice[]>();
  for (const contract of sortedChain(contracts)) {
    const expiry = contract.expiry ?? "Expiry unavailable";
    byExpiry.set(expiry, [...(byExpiry.get(expiry) ?? []), contract]);
  }
  return <div className="option-chain" aria-label="Listed Webull option chain">{[...byExpiry].map(([expiry, rows]) => <section className="chain-expiry" key={expiry}><h3>{expiry}</h3><div className="chain-columns"><div><h4>Calls</h4>{rows.filter((item) => item.right === "CALL").map((item) => <button className="chain-contract call" type="button" disabled={disabled} key={item.instrument_id} onClick={() => select(item)}><strong>{item.strike ?? "—"}</strong><span>{item.instrument_id}</span></button>)}</div><div><h4>Puts</h4>{rows.filter((item) => item.right === "PUT").map((item) => <button className="chain-contract put" type="button" disabled={disabled} key={item.instrument_id} onClick={() => select(item)}><strong>{item.strike ?? "—"}</strong><span>{item.instrument_id}</span></button>)}</div></div></section>)}</div>;
}

function Badge({ children, tone = "neutral" }: { children: React.ReactNode; tone?: "neutral" | "good" | "warn" | "bad" }) {
  return <span className={`badge badge-${tone}`}>{children}</span>;
}

function HealthRow({ item }: { item: ConnectionStatus }) {
  const tone = item.state === "healthy" ? "good" : item.state === "degraded" ? "warn" : "bad";
  return <div className="health-row"><div><strong>{item.name}</strong><span>{item.detail}</span></div><Badge tone={tone}>{item.state}</Badge></div>;
}

function FlowRow({ event, inspect }: { event: FlowEvent; inspect: () => void }) {
  return (
    <article className="flow-row">
      <div className="event-avatar">{event.symbol[0]}</div>
      <div className="flow-copy">
        <div className="flow-title"><strong>{event.symbol}</strong><Badge>{event.asset}</Badge><span>{event.instrument}</span></div>
        <p>{event.quantity} <span>- {event.quality}</span></p>
        <div className="flow-meta"><span>{event.id}</span><span>{event.observed}</span><Badge tone="good">{event.relevance}</Badge></div>
      </div>
      <div className="flow-action"><strong>{event.value}</strong><button onClick={inspect}>Review impact</button></div>
    </article>
  );
}

export function monitoredFlowEvent(trade: BiggestTrade): FlowEvent {
  return {
    id: trade.id, symbol: trade.ticker, instrument: trade.instrument,
    asset: trade.asset_type === "stock" ? "Stock" : "Option",
    quantity: `${trade.quantity ?? "—"} ${trade.asset_type === "stock" ? "shares" : "contracts"} × $${trade.price ?? "—"}`,
    value: `$${trade.notional ?? "—"}`, observed: new Date(trade.observed_at).toLocaleString(),
    delay: "", relevance: "Watched ticker", quality: "Execution observed; aggressor unknown",
  };
}

export function OverviewMonitor({ live, ingestion, trades, error, inspect }: { live: boolean; ingestion: IngestionStatus | null; trades: BiggestTradesResponse | null; error: string | null; inspect: () => void }) {
  const events = live ? (trades?.trades ?? []).map(monitoredFlowEvent) : mockDashboard.events;
  const empty = !trades ? "Loading monitored executions…" : !trades.watched_tickers.length ? "Configure a watchlist in Settings to monitor executions." : ingestion?.state === "stopped" ? "The backend is waiting for configured market-data access." : "No qualifying executions have been observed for the current watchlist yet.";
  return <article className="card flow-card">
    <div className="card-header"><div><h2>Biggest watched trades</h2><p>Top observed executions in your monitored universe</p></div><Badge tone={live ? error ? "warn" : "good" : "warn"}>{live ? error ? "REFRESH FAILED" : "API READY" : "MOCK EVENTS"}</Badge></div>
    {live && error && <p className="empty-flow" role="status">Could not refresh monitoring: {error}</p>}
    <div className="flow-list">{events.length ? events.map((event) => <FlowRow key={event.id} event={event} inspect={inspect} />) : !error && <p className="empty-flow">{empty}</p>}</div>
    <footer>Large activity is not a trade instruction.</footer>
  </article>;
}

function Overview({ setPage, live, connections }: { setPage: (page: Page) => void; live: boolean; connections: ConnectionStatus[] }) {
  const [ingestion, setIngestion] = useState<IngestionStatus | null>(null);
  const [monitorError, setMonitorError] = useState<string | null>(null);
  useEffect(() => {
    if (!live) return;
    let cancelled = false;
    let timer: number | undefined;
    async function refresh() {
      try {
        const status = await localApi.ingestionStatus();
        if (!cancelled) { setIngestion(status); setMonitorError(null); }
      } catch (reason) {
        if (!cancelled) setMonitorError(errorText(reason));
      } finally {
        if (!cancelled) timer = window.setTimeout(() => void refresh(), 3_000);
      }
    }
    void refresh();
    return () => { cancelled = true; window.clearTimeout(timer); };
  }, [live]);
  return (
    <>
      <section className="page-heading">
        <div>
          <p className="eyebrow">YOUR MARKET WORKSPACE</p>
          <h1>See the trade.<br /><span>Understand the exposure.</span></h1>
          <p className="lede">Reported executions, position context, and manual-review alternatives.</p>
        </div>
        <button className="primary" onClick={() => setPage("Alert rules")}>Review a rule</button>
      </section>
      <section className="metrics">
        <article><span>Monitored universe</span><strong>{live ? ingestion?.stockSymbolCount ?? "--" : "--"} <small>stocks</small> / {live ? ingestion?.optionContractCount ?? "--" : "--"} <small>options</small></strong><p>{live ? monitorError ? "Monitoring refresh failed" : ingestion ? `Monitoring ${ingestion.state}` : "Loading monitoring status…" : "Mock coverage"}</p></article>
        <article><span>Rule evaluation</span><strong>Dry run</strong><p>API simulation never sends Telegram</p></article>
        <article><span>Position data</span><strong>{live ? "Local" : "Demo"}</strong><p>Review before commit</p></article>
      </section>
      <section className="dashboard-grid">
        <BiggestTrades />
        <aside className="right-rail">
          <article className="card exposure-card">
            <div className="card-header"><h2>Your exposure</h2><Badge>REVIEWED DATA ONLY</Badge></div>
            <strong className="exposure-number">--<small>Load Positions for deterministic exposure</small></strong>
            <button className="secondary" onClick={() => setPage("Positions")}>Review positions -&gt;</button>
          </article>
          <article className="card"><div className="card-header"><h2>Local status</h2></div>{connections.map((item) => <HealthRow key={item.name} item={item} />)}</article>
        </aside>
      </section>
    </>
  );
}

function LegacyRules({ record, setNotice }: { record: (text: string) => void; setNotice: (value: Notice) => void }) {
  const [rules, setRules] = useState<AlertRuleView[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [editing, setEditing] = useState<AlertRuleView | null>(null);
  const [form, setForm] = useState({ rule_id: "", template: "A01", asset_type: "option", universe: "GME", minimum_quantity: "4980", minimum_notional: "1", rolling_window_seconds: "60" });
  const load = async () => { setLoading(true); try { setRules((await localApi.listRules()).filter((item) => item.state !== "archived")); } catch (error) { setNotice({ tone: "bad", text: errorText(error) }); } finally { setLoading(false); } };
  useEffect(() => { void load(); }, []);
  const edit = (key: keyof typeof form, value: string) => setForm((current) => ({ ...current, [key]: value }));
  function beginEdit(rule: AlertRuleView) { setEditing(rule); setForm({ rule_id: rule.rule_id, template: String(rule.rule.template ?? "A01"), asset_type: String(rule.rule.asset_type ?? "option"), universe: (rule.rule.universe as string[] | undefined)?.join(", ") ?? "", minimum_quantity: String(rule.rule.minimum_quantity ?? "1"), minimum_notional: String(rule.rule.minimum_notional ?? "1"), rolling_window_seconds: String(rule.rule.rolling_window_seconds ?? "60") }); }
  async function createRule(event: React.FormEvent) {
    event.preventDefault(); setSaving(true);
    try {
      const payload = { rule_id: form.rule_id.trim().toLowerCase().replace(/[^a-z0-9-]+/g, "-"), template: form.template, asset_type: form.asset_type, universe: form.universe.split(",").map((item) => item.trim().toUpperCase()).filter(Boolean), minimum_quantity: form.minimum_quantity || "1", minimum_notional: form.minimum_notional || "1", rolling_window_seconds: form.rolling_window_seconds || "60", destination_id: "local", expires_after_seconds: "60" };
      if (!payload.rule_id) throw new Error("Enter a rule name.");
      if (editing) await localApi.reviseRule(editing.rule_id, editing.revision, payload); else await localApi.createRule(payload);
      await load(); setEditing(null); setForm((current) => ({ ...current, rule_id: "" })); setNotice({ tone: "good", text: editing ? "Alert rule updated." : "Alert rule saved and active." }); record(`${editing ? "Updated" : "Created"} alert rule ${payload.rule_id}`);
    } catch (error) { setNotice({ tone: "bad", text: errorText(error) }); } finally { setSaving(false); }
  }
  async function changeRule(rule: AlertRuleView, action: "pause" | "resume" | "archive") { try { if (action === "archive") await localApi.deleteRule(rule.rule_id); else await localApi.pauseRule(rule.rule_id, action === "resume" ? null : undefined); await load(); setNotice({ tone: "good", text: `Rule ${action === "archive" ? "deleted" : `${action}d`}.` }); } catch (error) { setNotice({ tone: "bad", text: errorText(error) }); } }

  return (
    <section>
      {editing && <p className="muted-copy">Editing {editing.rule_id}; submit the form to save the revision, or use Cancel to leave it unchanged.</p>}
      <div className="page-heading compact"><div><p className="eyebrow">RULE MANAGEMENT</p><h1>Alert rules</h1><p className="lede">Create and manage durable threshold rules for executions and one-minute aggregates. Rules remain read-only and do not place orders.</p></div><Badge tone="warn">NO DELIVERY</Badge></div>
      <article className="card padded-card"><h2>New rule</h2><form className="rule-form" onSubmit={createRule}><label>Name<input value={form.rule_id} placeholder="gme-option-size" onChange={(event) => edit("rule_id", event.target.value)} /></label><label>Rule type<select value={form.template} onChange={(event) => edit("template", event.target.value)}><option value="A01">Single trade threshold</option><option value="A03">1-minute aggregate</option></select></label><label>Asset<select value={form.asset_type} onChange={(event) => edit("asset_type", event.target.value)}><option value="option">Options</option><option value="stock">Stocks</option></select></label><label>Underlying or instrument universe<input value={form.universe} placeholder="GME (comma separated)" onChange={(event) => edit("universe", event.target.value)} /></label><label>Minimum size<input type="number" min="1" step="1" value={form.minimum_quantity} onChange={(event) => edit("minimum_quantity", event.target.value)} /></label><label>Minimum notional ($)<input type="number" min="1" step="0.01" value={form.minimum_notional} onChange={(event) => edit("minimum_notional", event.target.value)} /></label>{form.template === "A03" && <label>Window (seconds)<input type="number" min="1" step="1" value={form.rolling_window_seconds} onChange={(event) => edit("rolling_window_seconds", event.target.value)} /></label>}<div className="action-row"><button className="primary" type="submit" disabled={saving}>{saving ? "Saving..." : "Save rule"}</button></div></form><p className="muted-copy">For a notional-only rule, use minimum size 1. Option universes match either the exact contract or its underlying ticker.</p></article>
      <article className="card padded-card"><div className="card-header"><div><h2>Saved rules</h2><p>{loading ? "Loading rules..." : `${rules.length} configured rule${rules.length === 1 ? "" : "s"}.`}</p></div><button className="quiet" type="button" onClick={() => void load()} disabled={loading}>Refresh</button></div>{!loading && !rules.length && <p className="empty-flow">No rules saved yet.</p>}{rules.map((item) => <div className="health-row" key={item.rule_id}><div><strong>{item.rule_id}</strong><span>{String(item.rule.template)} · {String(item.rule.asset_type)} · {(item.rule.universe as string[] | undefined)?.join(", ") || "all watched instruments"} · size ≥ {String(item.rule.minimum_quantity)} · notional ≥ ${String(item.rule.minimum_notional)}</span></div><div className="action-row"><Badge tone={item.state === "active" ? "good" : item.state === "paused" ? "warn" : "neutral"}>{item.state}</Badge>{item.state === "active" && <button className="quiet" type="button" onClick={() => void changeRule(item, "pause")}>Pause</button>}{item.state !== "archived" && <button className="quiet" type="button" onClick={() => void changeRule(item, "archive")}>Archive</button>}</div></div>)}</article>
    </section>
  );
}

function AlertLog() {
  const [items, setItems] = useState<NotificationHistoryItem[]>([]);
  const [loading, setLoading] = useState(true);
  useEffect(() => { let cancelled = false; const refresh = () => { void localApi.notificationHistory().then((value) => { if (!cancelled) setItems(value); }).finally(() => { if (!cancelled) setLoading(false); }); }; refresh(); const timer = window.setInterval(refresh, 5000); return () => { cancelled = true; window.clearInterval(timer); }; }, []);
  return <section><div className="page-heading compact"><div><p className="eyebrow">DELIVERY HISTORY</p><h1>Alert log</h1><p className="lede">Triggered alerts and Telegram delivery attempts. Refreshes every five seconds.</p></div></div><article className="card padded-card">{loading ? <p className="muted-copy">Loading alert history...</p> : !items.length ? <p className="empty-flow">No alerts have fired yet.</p> : items.map((item) => <div className="health-row" key={item.notification_id}><div><strong>{item.kind.toUpperCase()} · {new Date(item.created_at).toLocaleString()}</strong><span>{item.text}</span>{item.last_error && <span className="alert-error">{item.last_error}</span>}</div><Badge tone={item.state === "sent" ? "good" : item.state === "dead" ? "bad" : "warn"}>{item.state}</Badge></div>)}</article></section>;
}

export interface AlertWatchItem { key: string; label: string; assetType: "stock" | "option"; universe: string }

export function alertWatchItems(settings: WatchSettings): AlertWatchItem[] {
  const items: AlertWatchItem[] = [];
  for (const symbol of settings.stock_symbols) items.push({ key: `stock:${symbol}`, label: `${symbol} - stock`, assetType: "stock", universe: symbol });
  for (const symbol of settings.option_chains) items.push({ key: `chain:${symbol}`, label: `${symbol} - all options`, assetType: "option", universe: symbol });
  for (const contract of settings.option_contracts) items.push({ key: `option:${contract.instrument_id}`, label: `${contract.instrument_id} - individual option`, assetType: "option", universe: contract.instrument_id });
  return items.sort((left, right) => left.label.localeCompare(right.label));
}

export function alertRuleTypeLabel(template: unknown): string {
  return template === "A01" ? "Single trade threshold" : template === "A03" ? "1-minute aggregate" : String(template || "Alert rule");
}

function Rules({ record, setNotice }: { record: (text: string) => void; setNotice: (value: Notice) => void }) {
  const [rules, setRules] = useState<AlertRuleView[]>([]);
  const [watchSettings, setWatchSettings] = useState<WatchSettings | null>(null);
  const [loading, setLoading] = useState(true);
  const [editing, setEditing] = useState<AlertRuleView | null>(null);
  const [saving, setSaving] = useState(false);
  const [watchSearch, setWatchSearch] = useState("");
  const [form, setForm] = useState({ rule_id: "", template: "A01", watch_key: "", minimum_quantity: "1", minimum_notional: "1", rolling_window_seconds: "60", notification_color: "blue" });
  const watchItems = watchSettings ? alertWatchItems(watchSettings) : [];
  const selectedWatchItem = watchItems.find((item) => item.key === form.watch_key);
  const load = async () => {
    setLoading(true);
    try {
      const [savedRules, savedWatchSettings] = await Promise.all([localApi.listRules(), localApi.watchSettings()]);
      setRules(savedRules.filter((item) => item.state === "active" || item.state === "paused"));
      setWatchSettings(savedWatchSettings);
    } catch (error) { setNotice({ tone: "bad", text: errorText(error) }); }
    finally { setLoading(false); }
  };
  useEffect(() => { void load(); }, []);
  const edit = (key: keyof typeof form, value: string) => setForm((current) => ({ ...current, [key]: value }));
  const selectWatchItem = (value: string) => {
    setWatchSearch(value);
    const normalized = value.trim().toUpperCase();
    const match = watchItems.find((item) => item.key.toUpperCase() === normalized || item.label.toUpperCase() === normalized);
    edit("watch_key", match?.key ?? "");
  };
  const beginEdit = (rule: AlertRuleView) => {
    const assetType = String(rule.rule.asset_type ?? "option");
    const universe = (rule.rule.universe as string[] | undefined)?.[0] ?? "";
    const match = watchItems.find((item) => item.assetType === assetType && item.universe === universe);
    setEditing(rule);
    setWatchSearch(match?.label ?? universe);
    setForm({ rule_id: rule.rule_id, template: String(rule.rule.template ?? "A01"), watch_key: match?.key ?? "", minimum_quantity: String(rule.rule.minimum_quantity ?? "1"), minimum_notional: String(rule.rule.minimum_notional ?? "1"), rolling_window_seconds: String(rule.rule.rolling_window_seconds ?? "60"), notification_color: String(rule.rule.notification_color ?? "blue") });
  };
  async function save(event: React.FormEvent) {
    event.preventDefault();
    if (!selectedWatchItem) { setNotice({ tone: "bad", text: "Select an item from the watchlist." }); return; }
    setSaving(true);
    try {
      const payload = { rule_id: form.rule_id.trim().toLowerCase().replace(/[^a-z0-9-]+/g, "-"), template: form.template, asset_type: selectedWatchItem.assetType, universe: [selectedWatchItem.universe], minimum_quantity: form.minimum_quantity || "1", minimum_notional: form.minimum_notional || "1", rolling_window_seconds: form.rolling_window_seconds || "60", notification_color: form.notification_color, destination_id: "local", expires_after_seconds: "60" };
      if (editing) await localApi.reviseRule(editing.rule_id, editing.revision, payload); else await localApi.createRule(payload);
      setEditing(null); setWatchSearch(""); setForm((current) => ({ ...current, rule_id: "", watch_key: "" }));
      await load(); record(`${editing ? "Updated" : "Created"} alert rule ${payload.rule_id}`); setNotice({ tone: "good", text: editing ? "Rule updated." : "Rule created." });
    } catch (error) { setNotice({ tone: "bad", text: errorText(error) }); }
    finally { setSaving(false); }
  }
  async function action(rule: AlertRuleView, kind: "pause" | "resume" | "delete") { try { if (kind === "delete") await localApi.deleteRule(rule.rule_id); else if (kind === "resume") await localApi.resumeRule(rule.rule_id); else await localApi.pauseRule(rule.rule_id); await load(); setNotice({ tone: "good", text: kind === "delete" ? "Rule deleted." : `Rule ${kind}d.` }); } catch (error) { setNotice({ tone: "bad", text: errorText(error) }); } }
  const colorMarker = (color: unknown) => ({ red: "🔴", orange: "🟠", yellow: "🟡", green: "🟢", blue: "🔵", purple: "🟣", white: "⚪" }[String(color ?? "blue")] ?? "🔵");
  const row = (rule: AlertRuleView) => <div className="health-row" key={rule.rule_id}><div><strong>{colorMarker(rule.rule.notification_color)} {rule.rule_id}</strong><span><b>{alertRuleTypeLabel(rule.rule.template)} - </b>{String(rule.rule.asset_type)} - {(rule.rule.universe as string[] | undefined)?.join(", ") || "all watched instruments"} - size &gt;= {String(rule.rule.minimum_quantity)} - notional &gt;= ${String(rule.rule.minimum_notional)}</span></div><div className="action-row"><span>{rule.state}</span>{rule.state === "active" ? <button className="quiet" type="button" onClick={() => void action(rule, "pause")}>Pause</button> : <button className="quiet" type="button" onClick={() => void action(rule, "resume")}>Resume</button>}<button className="quiet" type="button" onClick={() => beginEdit(rule)}>Edit</button><button className="quiet" type="button" onClick={() => void action(rule, "delete")}>Delete</button></div></div>;
  if (loading) return <section><div className="page-heading compact"><div><p className="eyebrow">RULE MANAGEMENT</p><h1>Alert rules</h1><p className="lede">Loading watchlist...</p></div></div></section>;
  if (!watchItems.length) return <section><div className="page-heading compact"><div><p className="eyebrow">RULE MANAGEMENT</p><h1>Alert rules</h1><p className="lede">Manage durable threshold rules for executions and one-minute aggregates.</p></div></div><article className="card empty-state" role="alert"><h2>A watchlist is required</h2><p>Add a stock, an all-options chain, or an individual option on the Settings page before creating or managing alert rules.</p></article></section>;
  return <section><div className="page-heading compact"><div><p className="eyebrow">RULE MANAGEMENT</p><h1>Alert rules</h1><p className="lede">Manage durable threshold rules for executions and one-minute aggregates.</p></div></div><article className="card padded-card"><p className="eyebrow">RULE MANAGEMENT</p><h2>{editing ? `Edit rule: ${editing.rule_id}` : "New Rule"}</h2><form className="rule-form" onSubmit={save}><label>Name<input value={form.rule_id} disabled={!!editing} onChange={(event) => edit("rule_id", event.target.value)} /></label><label>Rule type<select value={form.template} onChange={(event) => edit("template", event.target.value)}><option value="A01">Single trade threshold</option><option value="A03">1-minute aggregate</option></select></label><label>Watched item<input list="alert-watchlist-items" value={watchSearch} placeholder="Type to search the watchlist" autoComplete="off" onChange={(event) => selectWatchItem(event.target.value)} /><datalist id="alert-watchlist-items">{watchItems.map((item) => <option key={item.key} value={item.label} />)}</datalist></label><label>Notification color<select value={form.notification_color} onChange={(event) => edit("notification_color", event.target.value)}><option value="red">🔴 Red</option><option value="orange">🟠 Orange</option><option value="yellow">🟡 Yellow</option><option value="green">🟢 Green</option><option value="blue">🔵 Blue</option><option value="purple">🟣 Purple</option><option value="white">⚪ White</option></select><span className="field-help">Telegram uses a colored marker because Markdown does not support colored text.</span></label><label>Minimum size<input type="number" min="1" value={form.minimum_quantity} onChange={(event) => edit("minimum_quantity", event.target.value)} /></label><label>Minimum notional ($)<input type="number" min="1" step="0.01" value={form.minimum_notional} onChange={(event) => edit("minimum_notional", event.target.value)} /></label>{form.template === "A03" && <label>Window (seconds)<input type="number" min="1" value={form.rolling_window_seconds} onChange={(event) => edit("rolling_window_seconds", event.target.value)} /></label>}<div className="action-row"><button className="primary" type="submit" disabled={saving || !selectedWatchItem}>{saving ? "Saving..." : editing ? "Update rule" : "Save rule"}</button>{editing && <button className="quiet" type="button" onClick={() => { setEditing(null); setWatchSearch(""); edit("watch_key", ""); }}>Cancel</button>}</div></form></article><article className="card padded-card"><div className="card-header"><div><p className="eyebrow">RULE MANAGEMENT</p><h2>Saved Rules</h2><p>{`${rules.length} configured rule${rules.length === 1 ? "" : "s"}.`}</p></div><button className="quiet" type="button" onClick={() => void load()} disabled={loading}>Refresh</button></div>{(["active", "paused"] as const).map((state) => { const matching = rules.filter((item) => item.state === state); return <section className="saved-rule-group" key={state}><h3>{state === "active" ? "Active" : "Paused"}</h3>{matching.length ? matching.map(row) : <p className="muted-copy">No {state} rules.</p>}</section>; })}</article></section>;
}

function Positions({
  snapshot,
  exposure,
  setSnapshot,
  setExposure,
  record,
  setNotice,
}: {
  snapshot: PositionSnapshot | null;
  exposure: ExposureReport | null;
  setSnapshot: (value: PositionSnapshot) => void;
  setExposure: (value: ExposureReport) => void;
  record: (text: string) => void;
  setNotice: (value: Notice) => void;
}) {
  const [draft, setDraft] = useState<ImportDraft | null>(null);
  const [loading, setLoading] = useState(false);

  async function load() {
    setLoading(true);
    try {
      const [nextSnapshot, nextExposure] = await Promise.all([localApi.positions(accountId), localApi.exposure(accountId)]);
      setSnapshot(nextSnapshot);
      setExposure(nextExposure);
      setNotice({ tone: "good", text: `Loaded reviewed snapshot v${nextSnapshot.version}.` });
    } catch {
      setNotice({ tone: "warn", text: "No committed demo snapshot exists yet. Create and review one below." });
    } finally {
      setLoading(false);
    }
  }

  async function createReview() {
    try {
      const next = await localApi.createImport({
        account_id: accountId,
        source: "ocr",
        expected_position_version: snapshot?.version ?? 0,
        rows: [{ instrument_id: "NVDA", underlying: "NVDA", asset_type: "stock", quantity: "100", underlying_price: "150", requires_review: ["quantity"] }],
      });
      setDraft(next);
      record("Created a review-required position draft");
    } catch (error) {
      setNotice({ tone: "bad", text: errorText(error) });
    }
  }

  async function confirmReview() {
    if (!draft) return;
    try {
      setDraft(await localApi.updateImport(draft.import_id, { rows: [{ instrument_id: "NVDA", underlying: "NVDA", asset_type: "stock", quantity: "100", underlying_price: "150", requires_review: [] }] }));
      record("Confirmed position import quantity");
    } catch (error) {
      setNotice({ tone: "bad", text: errorText(error) });
    }
  }

  async function commit() {
    if (!draft) return;
    try {
      const next = await localApi.commitImport(draft.import_id);
      setSnapshot(next);
      setDraft(null);
      setExposure(await localApi.exposure(accountId));
      record(`Committed snapshot v${next.version}`);
      setNotice({ tone: "good", text: "Reviewed snapshot committed. No brokerage account was changed." });
    } catch (error) {
      setNotice({ tone: "bad", text: errorText(error) });
    }
  }

  return (
    <section>
      <div className="page-heading compact"><div><p className="eyebrow">POSITION BOOK</p><h1>Positions</h1><p className="lede">This area is an unfinished prototype and is not ready for use.</p></div><Badge tone="warn">NOT IMPLEMENTED</Badge></div>
      <div className="not-implemented-notice" role="status">Positions is not implemented. The controls below are prototype scaffolding and may be removed or replaced.</div>
      <div className="action-row"><button className="quiet" disabled={loading} onClick={() => void load()}>{loading ? "Loading..." : "Refresh prototype snapshot"}</button></div>
      <article className="card"><div className="table-scroll"><table><thead><tr><th>Instrument</th><th>Underlying</th><th>Asset</th><th>Quantity</th></tr></thead><tbody>{snapshot?.positions.map((position) => <tr key={position.instrument_id}><td><strong>{position.instrument_id}</strong></td><td>{position.underlying}</td><td>{position.asset_type}</td><td>{position.quantity}</td></tr>) ?? <tr><td colSpan={4}>No snapshot loaded.</td></tr>}</tbody></table></div></article>
      {exposure && <article className="card padded-card"><h2>Deterministic exposure - v{exposure.snapshot_version}</h2>{exposure.by_underlying.map((item) => <p key={item.underlying}><strong>{item.underlying}</strong> - net delta {item.known_delta_shares} - dollars {item.net_delta_dollars ?? "unavailable"} - <Badge tone={item.is_complete ? "good" : "warn"}>{item.is_complete ? "complete" : "partial"}</Badge></p>)}</article>}
      <article className="card padded-card">
        <h2>Import review</h2>
        <p>Sample draft: NVDA 100 shares at illustrative $150 underlying price.</p>
        {!draft && <button className="primary" onClick={() => void createReview()}>Create review-required draft</button>}
        {draft?.status === "review_required" && <div className="review-actions"><Badge tone="warn">REVIEW REQUIRED</Badge><p>Confirm quantity before commit.</p><button className="primary" onClick={() => void confirmReview()}>Confirm sample quantity</button></div>}
        {draft?.status === "ready_for_commit" && <div className="review-actions"><Badge tone="good">READY TO COMMIT</Badge><p>Commit writes only the local position representation.</p><button className="primary" onClick={() => void commit()}>Commit reviewed snapshot</button></div>}
      </article>
    </section>
  );
}

function Suggestions({
  snapshot,
  suggestions,
  setSuggestions,
  record,
  setNotice,
}: {
  snapshot: PositionSnapshot | null;
  suggestions: SuggestionsResponse | null;
  setSuggestions: (value: SuggestionsResponse) => void;
  record: (text: string) => void;
  setNotice: (value: Notice) => void;
}) {
  const [loading, setLoading] = useState(false);

  async function generate() {
    setLoading(true);
    try {
      const next = await localApi.suggestions(accountId);
      setSuggestions(next);
      record(`Loaded suggestion result: ${next.status}`);
    } catch (error) {
      setNotice({ tone: "warn", text: snapshot ? errorText(error) : "Commit a reviewed position snapshot first." });
    } finally {
      setLoading(false);
    }
  }

  return (
    <section>
      <div className="page-heading compact"><div><p className="eyebrow">MANUAL REVIEW ONLY</p><h1>Suggestions</h1><p className="lede">This area is an unfinished prototype and is not ready for use.</p></div><Badge tone="warn">NOT IMPLEMENTED</Badge></div>
      <div className="not-implemented-notice" role="status">Suggestions is not implemented. Any candidates shown below are prototype output.</div>
      <div className="action-row"><button className="primary" disabled={loading} onClick={() => void generate()}>{loading ? "Loading..." : "Load prototype candidates"}</button></div>
      {suggestions ? (
        <article className="card padded-card">
          <Badge tone={suggestions.status === "deterministic_candidates" ? "good" : "warn"}>{suggestions.status}</Badge>
          {suggestions.reason && <p>{suggestions.reason}</p>}
          <div className="candidate-list">{suggestions.candidates.map((candidate) => <article key={candidate.id} className="candidate"><h2>{candidate.action}</h2><p>{candidate.instrument_id ? `${candidate.side} ${candidate.quantity} ${candidate.instrument_id}` : "No action; retain the reviewed position."}</p><small>Snapshot v{candidate.snapshot_version} - manual review required</small></article>)}</div>
        </article>
      ) : (
        <article className="card empty-state"><div className="empty-mark">&lt;&gt;</div><h2>Start with a reviewed position book</h2><p>Incomplete exposure returns an abstention instead of a sized idea.</p></article>
      )}
    </section>
  );
}

function Settings({ notificationsEnabled, setNotificationsEnabled, testNotification }: { notificationsEnabled: boolean; setNotificationsEnabled: (value: boolean) => void; testNotification: () => void | Promise<void> }) {
  const [running, setRunning] = useState(false);
  const [oiTopMovers, setOiTopMovers] = useState(5);
  const [probe, setProbe] = useState<CapabilityProbeReport | null>(null);
  const [ingestion, setIngestion] = useState<IngestionStatus | null>(null);
  const [ingestionBusy, setIngestionBusy] = useState(false);
  const [symbols, setSymbols] = useState("");
  const [allOptions, setAllOptions] = useState<string[]>([]);
  const [settingsLoaded, setSettingsLoaded] = useState(false);
  const [tickerLookup, setTickerLookup] = useState("");
  const [selectedTicker, setSelectedTicker] = useState<{ symbol: string; name: string } | null>(null);
  const [selectingTickerOptions, setSelectingTickerOptions] = useState(false);
  const [tickerSearching, setTickerSearching] = useState(false);
  const [tickerSearchError, setTickerSearchError] = useState<string | null>(null);
  const [instrumentSuggestions, setInstrumentSuggestions] = useState<{ symbol: string; name: string; sub_category: string; status?: string }[]>([]);
  const [catalogBusy, setCatalogBusy] = useState(false);
  const [catalogUpdatedAt, setCatalogUpdatedAt] = useState<string | null>(null);
  const [chainUnderlying, setChainUnderlying] = useState("NVDA");
  const [expirations, setExpirations] = useState<string[]>([]);
  const [contractsByExpiry, setContractsByExpiry] = useState<Record<string, OptionContractChoice[]>>({});
  const [expandedExpirations, setExpandedExpirations] = useState<Set<string>>(() => new Set());
  const [chainBusy, setChainBusy] = useState(false);
  const [loadingExpiry, setLoadingExpiry] = useState<string | null>(null);
  const [contracts, setContracts] = useState<OptionContractInput[]>([]);
  const [message, setMessage] = useState<Notice>(null);
  useEffect(() => { if (!message) return; const timer = window.setTimeout(() => setMessage(null), 10000); return () => window.clearTimeout(timer); }, [message]);
  useEffect(() => { let active = true; void localApi.notificationSettings().then((value) => { if (active) setOiTopMovers(value.oi_top_movers); }).catch((error) => { if (active) setMessage({ tone: "bad", text: errorText(error) }); }); return () => { active = false; }; }, []);

  async function saveOiTopMovers(value: number) {
    if (!Number.isInteger(value) || value < 1 || value > 10) { setMessage({ tone: "warn", text: "OI top movers must be between 1 and 10." }); return; }
    try { const saved = await localApi.saveNotificationSettings(notificationsEnabled, value); setOiTopMovers(saved.oi_top_movers); setMessage({ tone: "good", text: `Daily OI summaries will include up to ${saved.oi_top_movers} gainers and ${saved.oi_top_movers} decliners.` }); }
    catch (error) { setMessage({ tone: "bad", text: errorText(error) }); }
  }

  async function runProbe() {
    setRunning(true);
    try {
      setProbe(await localApi.probeCapabilities());
      setMessage({ tone: "good", text: "Capability probe completed. Only redacted states and codes are shown." });
    } catch (error) {
      setMessage({ tone: "bad", text: errorText(error) });
    } finally {
      setRunning(false);
    }
  }

  async function refreshIngestion() {
    setIngestionBusy(true);
    try { setIngestion(await localApi.ingestionStatus()); }
    catch (error) { setMessage({ tone: "bad", text: errorText(error) }); }
    finally { setIngestionBusy(false); }
  }
  useEffect(() => {
    let cancelled = false;
    setInstrumentSuggestions([]);
    setTickerSearchError(null);
    if (selectedTicker || !tickerLookup.trim()) { setTickerSearching(false); return; }
    setTickerSearching(true);
    const timer = window.setTimeout(() => {
      void localApi.searchInstruments(tickerLookup).then((value) => {
        if (!cancelled) {
          setInstrumentSuggestions(value.instruments);
          setCatalogUpdatedAt(value.updated_at);
        }
      }).catch((error) => { if (!cancelled) setTickerSearchError(errorText(error)); })
        .finally(() => { if (!cancelled) setTickerSearching(false); });
    }, 250);
    return () => { cancelled = true; window.clearTimeout(timer); };
  }, [tickerLookup, selectedTicker]);
  async function refreshCatalog() { setCatalogBusy(true); try { const result = await localApi.refreshInstruments(); setCatalogUpdatedAt(result.updated_at); setMessage({ tone: "good", text: `Instrument catalog updated (${result.count} symbols).` }); } catch (error) { setMessage({ tone: "bad", text: errorText(error) }); } finally { setCatalogBusy(false); } }

  useEffect(() => {
    let cancelled = false;
    void localApi.watchSettings().then((value) => {
      if (cancelled) return;
      setSymbols(value.stock_symbols.join(", "));
      setContracts(value.option_contracts);
      setAllOptions(value.option_chains);
      setSettingsLoaded(true);
    }).catch((error) => { if (!cancelled) setMessage({ tone: "bad", text: errorText(error) }); });
    const refresh = () => { void localApi.ingestionStatus().then((value) => { if (!cancelled) setIngestion(value); }).catch(() => {}); };
    refresh();
    const timer = window.setInterval(refresh, 3000);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, []);

  async function saveSettings() {
    setIngestionBusy(true);
    try {
      await localApi.saveWatchSettings({ stock_symbols: watchlist, option_contracts: contracts, option_chains: allOptions });
      setMessage({ tone: "good", text: "Watch settings saved. The backend applies changes automatically and keeps collecting while the browser is closed." });
      setIngestion(await localApi.ingestionStatus());
    } catch (error) { setMessage({ tone: "bad", text: errorText(error) }); }
    finally { setIngestionBusy(false); }
  }

  function watchAllOptions() {
    const ticker = chainUnderlying.trim().toUpperCase();
    if (!/^[A-Z][A-Z.-]{0,11}$/.test(ticker)) { setMessage({ tone: "warn", text: "Enter a valid underlying ticker." }); return; }
    setAllOptions((items) => [...new Set([...items, ticker])]);
    setMessage({ tone: "good", text: "Option chain saved. The backend will begin discovering contracts." });
  }

  const watchlist = [...new Set(symbols.split(",").map((value) => value.trim().toUpperCase()).filter(Boolean))];
  useEffect(() => {
    if (!settingsLoaded) return;
    const timer = window.setTimeout(() => { void saveSettings(); }, 250);
    return () => window.clearTimeout(timer);
  }, [symbols, contracts, allOptions, settingsLoaded]);
  function addTicker() {
    if (!selectedTicker) return;
    const ticker = selectedTicker.symbol;
    if (watchlist.includes(ticker)) {
      setMessage({ tone: "warn", text: `${ticker} is already on the watchlist.` });
      return;
    }
    setSymbols((current) => [...new Set([...current.split(",").map((value) => value.trim().toUpperCase()).filter(Boolean), ticker])].join(", "));
    setTickerLookup("");
    setSelectedTicker(null);
    setMessage({ tone: "good", text: `Saving ${ticker} to the watchlist...` });
  }

  function addTickerAndOptions() {
    if (!selectedTicker) return;
    const ticker = selectedTicker.symbol;
    if (!watchlist.includes(ticker)) setSymbols((current) => [...new Set([...current.split(",").map((value) => value.trim().toUpperCase()).filter(Boolean), ticker])].join(", "));
    setAllOptions((items) => [...new Set([...items, ticker])]);
    setTickerLookup("");
    setSelectedTicker(null);
    setMessage({ tone: "good", text: `Saving ${ticker} and all options to the watchlist...` });
  }

  async function selectTickerOptions() {
    if (!selectedTicker) return;
    const ticker = selectedTicker.symbol;
    setChainUnderlying(ticker);
    setSelectingTickerOptions(true);
    await loadChain(ticker);
  }

  function removeTicker(ticker: string) {
    setSymbols(watchlist.filter((item) => item !== ticker).join(", "));
  }

  async function loadChain(underlying = chainUnderlying) {
    setChainBusy(true);
    try {
      const result = await localApi.optionExpirations(underlying.trim().toUpperCase());
      setExpirations(result.expirations);
      setContractsByExpiry({});
      setExpandedExpirations(new Set());
      setMessage({ tone: "good", text: `${result.expirations.length} listed expiration dates loaded for ${result.underlying}.` });
    } catch (error) { setExpirations([]); setContractsByExpiry({}); setExpandedExpirations(new Set()); setMessage({ tone: "bad", text: errorText(error) }); }
    finally { setChainBusy(false); setSelectingTickerOptions(false); }
  }

  async function toggleExpiration(expiry: string) {
    if (expandedExpirations.has(expiry)) {
      setExpandedExpirations((current) => { const next = new Set(current); next.delete(expiry); return next; });
      return;
    }
    setExpandedExpirations((current) => new Set(current).add(expiry));
    if (contractsByExpiry[expiry]) return;
    setLoadingExpiry(expiry);
    try {
      const result = await localApi.optionContractsForExpiry(chainUnderlying.trim().toUpperCase(), expiry);
      setContractsByExpiry((current) => ({ ...current, [expiry]: result.contracts }));
    } catch (error) {
      setExpandedExpirations((current) => { const next = new Set(current); next.delete(expiry); return next; });
      setMessage({ tone: "bad", text: errorText(error) });
    } finally { setLoadingExpiry(null); }
  }

  function addContract(choice: OptionContractChoice) {
    const instrumentId = choice.instrument_id;
    const underlying = choice.underlying;
    if (contracts.some((item) => item.instrument_id === instrumentId)) { setMessage({ tone: "warn", text: "That option contract is already selected." }); return; }
    const nextContracts = [...contracts, { instrument_id: instrumentId, underlying }];
    setContracts(nextContracts);
    void localApi.saveWatchSettings({ stock_symbols: watchlist, option_contracts: nextContracts, option_chains: allOptions }).catch((error) => setMessage({ tone: "bad", text: errorText(error) }));
    setMessage({ tone: "good", text: `${instrumentId} saved to the watchlist.` });
  }

  return (
    <section>
      <div className="page-heading compact"><div><p className="eyebrow">LOCAL CONTROLS</p><h1>Settings &amp; health</h1><p className="lede">Run a read-only capability check for fresh Webull stock, option, and account access states.</p></div><button className="primary" disabled={running} onClick={() => void runProbe()}>{running ? "Probing" : "Run capability probe"}</button></div>
      {message && <div className={`banner banner-${message.tone}`} role="status">{message.text}<button type="button" onClick={() => setMessage(null)} aria-label="Dismiss message">×</button></div>}
      <article className="card">
        <div className="card-header"><div><h2>Webull access</h2><p>Operator-triggered and read-only. Secrets, account values, and raw provider errors are never displayed.</p></div><Badge tone={probe?.source === "operator_probe" ? "good" : "warn"}>{probe?.source === "operator_probe" ? "PROBED" : "NOT PROBED"}</Badge></div>
        {capabilityRows(probe).map((row) => <div className="health-row" key={row.label}><div><strong>{row.label}</strong><span>{row.detail}</span></div><Badge tone={row.state === "verified" ? "good" : row.state === "unavailable" ? "bad" : "warn"}>{row.state}</Badge></div>)}
      </article>
      <article className="card padded-card">
        <div className="card-header"><div><h2>Live market monitoring</h2><p>Save watched stocks, specific contracts, or entire option chains. The backend collects automatically, including while this page is closed.</p></div><Badge tone={ingestion?.state === "running" ? "good" : ingestion?.state === "stopped" ? "warn" : "neutral"}>{ingestion?.state ?? "unknown"}</Badge></div>
        <h2>Stock and options watchlist</h2>
        <div className="ticker-picker-block"><label className="field-label" htmlFor="ticker-lookup">Select symbol for stock or options</label>
        <div className="ticker-lookup">
          {selectedTicker ? <span className="watchlist-chip" aria-label="Selected ticker"><strong>{selectedTicker.symbol}</strong> {selectedTicker.name}<button type="button" aria-label="Clear selected ticker" disabled={ingestionBusy} onClick={() => { setSelectedTicker(null); setTickerLookup(""); }}>×</button></span> : <input id="ticker-lookup" className="text-input" placeholder="Search catalog by symbol or name" value={tickerLookup} onChange={(event) => setTickerLookup(event.target.value)} aria-describedby="ticker-selection-help" disabled={ingestionBusy || !settingsLoaded} />}
          {selectedTicker && <><button className="quiet" type="button" onClick={addTicker} disabled={ingestionBusy || !settingsLoaded}>Add ticker</button><button className="quiet" type="button" onClick={addTickerAndOptions} disabled={ingestionBusy || !settingsLoaded}>Add ticker and all options</button><button className="quiet" type="button" onClick={() => void selectTickerOptions()} disabled={ingestionBusy || selectingTickerOptions || !settingsLoaded}>{selectingTickerOptions ? "Loading options..." : "Select options"}</button></>}
        </div>
        <p id="ticker-selection-help" className="muted-copy">Select a catalog result to add its exact symbol. Spaces are preserved, including GME WS.</p>
        {!selectedTicker && tickerLookup.trim() && <div className="catalog-results" aria-label="Ticker search results" aria-busy={tickerSearching}>
          {tickerSearching ? <p role="status">Searching catalog...</p> : tickerSearchError ? <p role="alert">{tickerSearchError}</p> : instrumentSuggestions.length ? instrumentSuggestions.map((item) => <button type="button" className="catalog-result" key={item.symbol} disabled={ingestionBusy || !settingsLoaded} onClick={() => { setSelectedTicker(item); setInstrumentSuggestions([]); }}><strong>{item.symbol}</strong><span>{item.name} ({item.sub_category}{item.status ? `, ${item.status}` : ""})</span></button>) : <p role="status">No catalog matches. Try another symbol or company name.</p>}
        </div>}</div>
        <p className="muted-copy">Enter an exact US ticker such as AAPL, or select a contract using the option-chain picker. Changes save automatically. Provider validation occurs after saving; unknown symbols surface in connection health.</p>
        <div className="watchlist-chips" aria-label="Stock watchlist">{watchlist.map((ticker) => <span className="watchlist-chip" key={ticker}>{ticker}<button type="button" aria-label={`Remove ${ticker} from watchlist`} onClick={() => removeTicker(ticker)} disabled={ingestionBusy || !settingsLoaded}>×</button></span>)}</div>
        <p className="muted-copy">Watched stocks: {ingestion?.stockSymbolCount ?? watchlist.length}. Option contracts remain tied to their selected underlying ticker.</p>
        <div className="option-picker">
          <div><label className="field-label" htmlFor="chain-underlying">Option chain</label><p className="muted-copy">Load listed expiration dates, then expand one date to retrieve its exact Webull contract IDs. Expanded dates stay cached while collapsed.</p></div>
          <div className="contract-fields"><input id="chain-underlying" className="text-input underlying-input" aria-label="Option-chain underlying" placeholder="Underlying" value={chainUnderlying} onChange={(event) => setChainUnderlying(event.target.value)} disabled={chainBusy || ingestionBusy || !settingsLoaded} /><button className="quiet" type="button" disabled={chainBusy || ingestionBusy || !settingsLoaded} onClick={() => void loadChain()}>{chainBusy ? "Loading…" : "Load chain"}</button></div>
          <div className="action-row"><button className="quiet" type="button" disabled={ingestionBusy || !settingsLoaded} onClick={watchAllOptions}>Watch all options for this ticker</button></div>
          <p className="muted-copy">All listed strikes and expirations are discovered and refreshed by the backend. Large chains take longer to poll; coverage and delay are shown below.</p>
          <div className="watchlist-chips" aria-label="Watched option chains">{allOptions.map((ticker) => <span className="watchlist-chip" key={ticker}>{ticker} - all options<button type="button" aria-label={`Remove all options for ${ticker}`} disabled={ingestionBusy} onClick={() => setAllOptions((items) => items.filter((item) => item !== ticker))}>&times;</button></span>)}</div>
          {expirations.length > 0 && <OptionChain expirations={expirations} contractsByExpiry={contractsByExpiry} expanded={expandedExpirations} loadingExpiry={loadingExpiry} disabled={ingestionBusy || !settingsLoaded} select={addContract} toggle={(expiry) => void toggleExpiration(expiry)} />}
          {contracts.length > 0 && <ul className="contract-list" aria-label="Selected option contracts">{contracts.map((contract) => <li key={contract.instrument_id}><span><strong>{contract.instrument_id}</strong><small>{contract.underlying}</small></span><button className="remove-contract" type="button" aria-label={`Remove ${contract.instrument_id}`} disabled={ingestionBusy || !settingsLoaded} onClick={() => setContracts((items) => items.filter((item) => item.instrument_id !== contract.instrument_id))}>×</button></li>)}</ul>}
        </div>
        <div className="action-row"><button className="quiet" disabled={ingestionBusy} onClick={() => void refreshIngestion()}>Refresh status</button></div>
        <p className="muted-copy">Keeps the largest 10,000 ticks per watched stock or option contract, including provider metadata. Option totals use Webull's contract multiplier; trades awaiting metadata are stored and ranked when it arrives.</p>
        {ingestion?.configurationError && <p role="status">{ingestion.configurationError}</p>}
        {ingestion?.historyDescription && <p className="muted-copy">{ingestion.historyDescription} Startup history pending: {ingestion.historyPending ?? 0} instruments.</p>}
        {!!ingestion?.historyPendingChains?.length && <p role="status">Discovering option contracts for {ingestion.historyPendingChains.join(", ")}...</p>}
        {Object.entries(ingestion?.chainErrors ?? {}).map(([ticker, error]) => <p role="status" key={ticker}>{ticker}: {error}</p>)}
        {ingestionRows(ingestion).map((row) => <div className="health-row" key={row.label}><div><strong>{row.label}</strong><span>{row.detail}</span></div></div>)}
        <div className="feed-status"><h3>Connection health, coverage &amp; delay</h3>{feedRows(ingestion).map((row) => <div className="health-row" key={row.label}><div><strong>{row.label}</strong><span>{row.detail}</span></div><Badge tone={row.detail.startsWith("healthy") ? "good" : row.detail.startsWith("degraded") || row.detail.includes("Awaiting") ? "warn" : "neutral"}>{row.detail.split(" ")[0]}</Badge></div>)}</div>
      </article>
      <article className="card padded-card">
        <h2>Instrument catalog</h2>
        <p>Searchable ticker names and symbols are cached locally for typeahead. The backend refreshes the catalog when it is older than 24 hours.</p>
        <p className="muted-copy">Last updated: {catalogUpdatedAt ? new Date(catalogUpdatedAt).toLocaleString() : "Not loaded yet"}</p>
        <div className="action-row"><button className="quiet" type="button" onClick={() => void refreshCatalog()} disabled={catalogBusy}>{catalogBusy ? "Updating catalog..." : "Update instrument catalog"}</button></div>
      </article>
      <article className="card padded-card"><h2>Notifications</h2><p>Control Telegram alert delivery and the daily open-interest summary.</p><div className="action-row"><label className="notification-setting"><input type="checkbox" checked={notificationsEnabled} onChange={(event) => setNotificationsEnabled(event.target.checked)} /> Enable notifications</label><label className="notification-setting">OI movers per direction <input type="number" min="1" max="10" step="1" value={oiTopMovers} onChange={(event) => setOiTopMovers(Number(event.target.value))} onBlur={() => void saveOiTopMovers(oiTopMovers)} /></label><button className="quiet" type="button" onClick={testNotification}>Test notification</button></div><p className="muted-copy">After the daily OI update completes, Telegram receives up to this many positive movers and this many negative movers, ranked by estimated notional change.</p></article>
      <article className="card padded-card"><h2>Manual trading policy</h2><p>Whale Rider does not submit, preview, cancel, or modify broker orders.</p></article>
    </section>
  );
}

export function App() {
  const [page, setPage] = useState<Page>("Overview");
  const [api, setApi] = useState<ApiStatus | null>(null);
  const [snapshot, setSnapshot] = useState<PositionSnapshot | null>(null);
  const [exposure, setExposure] = useState<ExposureReport | null>(null);
  const [suggestions, setSuggestions] = useState<SuggestionsResponse | null>(null);
  const [notices, setNotices] = useState<{ id: number; value: Exclude<Notice, null> }[]>([]);
  const [notificationsEnabled, setNotificationsEnabled] = useState(() => localStorage.getItem("whale-rider.notifications-enabled") !== "false");
  function pushNotice(value: Notice) { if (!value) return; const id = Date.now() + Math.random(); setNotices((items) => [...items, { id, value }]); window.setTimeout(() => setNotices((items) => items.filter((item) => item.id !== id)), 10000); }

  useEffect(() => { void loadLocalApiStatus().then(setApi); }, []);

  const live = api?.mode === "live";
  const connections = live ? api.connections : api?.mode === "fallback" ? [{ name: "Local service", detail: api.reason, state: "unavailable" as const }] : [{ name: "Local service", detail: "Connecting to loopback API", state: "degraded" as const }];
  const mode = live ? "LOCAL API CONNECTED" : api?.mode === "fallback" ? "BACKEND UNAVAILABLE" : "CONNECTING";
  const record = (_text: string) => {};
  const notify = (value: Notice) => { if (notificationsEnabled) pushNotice(value); };
  const view = page === "Overview" ? <Overview setPage={setPage} live={live} connections={connections} /> : page === "Open interest" ? <OpenInterest /> : page === "Alert rules" ? <Rules record={record} setNotice={notify} /> : page === "Alert log" ? <AlertLog /> : page === "Positions" ? <Positions snapshot={snapshot} exposure={exposure} setSnapshot={setSnapshot} setExposure={setExposure} record={record} setNotice={notify} /> : page === "Suggestions" ? <Suggestions snapshot={snapshot} suggestions={suggestions} setSuggestions={setSuggestions} record={record} setNotice={notify} /> : <Settings notificationsEnabled={notificationsEnabled} setNotificationsEnabled={async (value) => { try { await localApi.saveNotificationSettings(value); setNotificationsEnabled(value); localStorage.setItem("whale-rider.notifications-enabled", String(value)); pushNotice({ tone: "good", text: `Telegram alert notifications ${value ? "enabled" : "disabled"}.` }); } catch (error) { pushNotice({ tone: "bad", text: errorText(error) }); } }} testNotification={async () => { try { const result = await localApi.testNotification(); pushNotice({ tone: "good", text: `Telegram notification delivered${result.message_id ? ` (message ${result.message_id})` : ""}.` }); } catch (error) { pushNotice({ tone: "bad", text: errorText(error) }); } }} />;

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <a className="brand" href="#overview" onClick={(event) => { event.preventDefault(); setPage("Overview"); }}><img className="brand-logo" src="/whale-rider.svg" alt="" /><span>Whale Rider<small>FLOW &amp; EXPOSURE</small></span></a>
        <p className="nav-label">WORKSPACE</p>
        <nav aria-label="Primary navigation">{pages.map((item) => <button key={item} className={page === item ? "nav-item active" : "nav-item"} aria-current={page === item ? "page" : undefined} onClick={() => setPage(item)}>{item}{item === "Positions" || item === "Suggestions" ? <small>Not implemented</small> : null}</button>)}</nav>
        <div className="sidebar-footer"><span className="status-dot" /> {mode}<p>{live ? "Same-origin local API" : api?.mode === "fallback" ? api.reason : "Checking local service"}</p></div>
      </aside>
      <div className="content">
        <header className="topbar"><div><span className="account-mark">P</span> Personal workspace <span className="subtle-text">/ {accountId}</span></div><div><Badge tone={live ? "good" : "warn"}>{mode}</Badge><span className="clock">{new Date().toLocaleTimeString()}</span></div></header>
        <main><div className="notification-stack" aria-live="polite">{notices.map((item) => <div className={`banner banner-${item.value.tone}`} role="status" key={item.id}>{item.value.text}<button onClick={() => setNotices((items) => items.filter((entry) => entry.id !== item.id))} aria-label="Dismiss message">x</button></div>)}</div>{view}</main>
        <footer className="app-footer">WHALE RIDER <span>Local MVP - manual trading only</span></footer>
      </div>
    </div>
  );
}

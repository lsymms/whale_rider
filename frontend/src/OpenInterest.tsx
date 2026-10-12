import { useEffect, useMemo, useState } from "react";
import { localApi, type OpenInterestContract, type OpenInterestPoint } from "./api";

export function linePoints(history: OpenInterestPoint[], width = 900, height = 340) {
  if (!history.length) return "";
  const values = history.map((item) => item.open_interest), low = Math.min(...values), high = Math.max(...values), spread = Math.max(1, high - low);
  return history.map((item, index) => `${48 + (history.length === 1 ? (width - 72) / 2 : index * (width - 72) / (history.length - 1))},${20 + (high - item.open_interest) * (height - 64) / spread}`).join(" ");
}

export function rankedContracts(contracts: OpenInterestContract[]) {
  return [...contracts].sort((left, right) => {
    const leftChange = left.open_interest_change === null ? -1 : Math.abs(left.open_interest_change);
    const rightChange = right.open_interest_change === null ? -1 : Math.abs(right.open_interest_change);
    const currentDifference = (right.latest_open_interest ?? -1) - (left.latest_open_interest ?? -1);
    return rightChange - leftChange || currentDifference || Number.parseFloat(left.strike ?? "Infinity") - Number.parseFloat(right.strike ?? "Infinity") || left.instrument.localeCompare(right.instrument);
  });
}

export function allContractsByOiChange(contracts: OpenInterestContract[]) {
  return [...contracts].sort((left, right) => {
    if (left.open_interest_change === null && right.open_interest_change !== null) return 1;
    if (left.open_interest_change !== null && right.open_interest_change === null) return -1;
    const changeDifference = Math.abs(right.open_interest_change ?? 0) - Math.abs(left.open_interest_change ?? 0);
    return changeDifference || (right.latest_open_interest ?? -1) - (left.latest_open_interest ?? -1) || left.instrument.localeCompare(right.instrument);
  });
}

export function expirationSummaries(contracts: OpenInterestContract[], underlying: string, right: "CALL" | "PUT") {
  const summaries = new Map<string, { expiration: string; current: number | null; change: number | null }>();
  for (const item of contracts) {
    if (item.underlying !== underlying || item.right !== right || !item.expiry) continue;
    const summary = summaries.get(item.expiry) ?? { expiration: item.expiry, current: null, change: null };
    if (item.latest_open_interest !== null) summary.current = (summary.current ?? 0) + item.latest_open_interest;
    if (item.open_interest_change !== null) summary.change = (summary.change ?? 0) + item.open_interest_change;
    summaries.set(item.expiry, summary);
  }
  return [...summaries.values()].sort((left, rightValue) => left.expiration.localeCompare(rightValue.expiration));
}

function expirationLabel(summary: { expiration: string; current: number | null; change: number | null }) {
  const current = summary.current === null ? "OI unavailable" : `${summary.current.toLocaleString()} OI`;
  const change = summary.change === null ? "no prior change" : `${summary.change >= 0 ? "+" : ""}${summary.change.toLocaleString()} change`;
  return `${summary.expiration} — ${current} (${change})`;
}

function changeText(value: number | null) {
  return value === null ? "No prior sample" : `${value >= 0 ? "+" : ""}${value.toLocaleString()} OI`;
}

export function OpenInterest() {
  const [contracts, setContracts] = useState<OpenInterestContract[]>([]);
  const [underlying, setUnderlying] = useState(""), [expiry, setExpiry] = useState(""), [right, setRight] = useState<"CALL" | "PUT">("CALL");
  const [selected, setSelected] = useState(""), [history, setHistory] = useState<OpenInterestPoint[]>([]);
  const [error, setError] = useState<string | null>(null), [loading, setLoading] = useState(true);
  const underlyings = useMemo(() => [...new Set(contracts.map((item) => item.underlying).filter(Boolean))].sort(), [contracts]);
  const allTrackedContracts = useMemo(() => allContractsByOiChange(contracts), [contracts]);
  const expirationChoices = useMemo(() => expirationSummaries(contracts, underlying, right), [contracts, underlying, right]);
  const expirations = useMemo(() => expirationChoices.map((item) => item.expiration), [expirationChoices]);
  const choices = useMemo(() => rankedContracts(contracts.filter((item) => item.underlying === underlying && item.expiry === expiry && item.right === right)), [contracts, underlying, expiry, right]);

  useEffect(() => { let active = true; void localApi.openInterestOptions().then(({ contracts: values }) => { if (active) { setContracts(values); setUnderlying((current) => current && values.some((item) => item.underlying === current) ? current : [...new Set(values.map((item) => item.underlying))].sort()[0] || ""); } }).catch((reason) => active && setError(reason instanceof Error ? reason.message : String(reason))).finally(() => active && setLoading(false)); return () => { active = false; }; }, []);
  useEffect(() => { setExpiry((current) => expirations.includes(current) ? current : expirations[0] || ""); }, [expirations]);
  useEffect(() => { setSelected((current) => choices.some((item) => item.instrument === current) ? current : choices[0]?.instrument || ""); }, [choices]);
  useEffect(() => { if (!selected) { setHistory([]); return; } let active = true; setLoading(true); setError(null); void localApi.openInterestHistory(selected).then((result) => active && setHistory(result.history)).catch((reason) => active && setError(reason instanceof Error ? reason.message : String(reason))).finally(() => active && setLoading(false)); return () => { active = false; }; }, [selected]);

  const points = useMemo(() => linePoints(history), [history]), values = history.map((item) => item.open_interest), latest = history.at(-1), prior = history.at(-2), change = latest && prior ? latest.open_interest - prior.open_interest : null;
  return <section><div className="page-heading compact"><div><p className="eyebrow">DAILY POSITIONING</p><h1>Open interest</h1><p className="lede">Daily Webull open-interest snapshots for options already tracked by the backend.</p></div></div><article className="card oi-card"><div className="card-header"><div><h2>Option open interest</h2><p>Choose a tracked contract. Contracts are ranked by the largest change from their previous sample.</p></div></div>
    {allTrackedContracts.length > 0 && <section className="oi-all-contracts"><div><h3>All tracked options</h3><p>Ordered by absolute OI change, largest first.</p></div><div className="table-scroll" role="region" aria-label="All tracked options ordered by absolute open interest change" tabIndex={0}><table><thead><tr><th>Contract</th><th>Underlying</th><th>Expiration</th><th>Type</th><th>Strike</th><th>Current OI</th><th>OI change</th></tr></thead><tbody>{allTrackedContracts.map((item) => <tr key={item.instrument}><td><button type="button" className="oi-contract-link" onClick={() => { setUnderlying(item.underlying); setRight(item.right === "PUT" ? "PUT" : "CALL"); setExpiry(item.expiry ?? ""); setSelected(item.instrument); }}>{item.instrument}</button></td><td>{item.underlying}</td><td>{item.expiry ?? "—"}</td><td><span className={`badge ${item.right === "PUT" ? "option-type-put" : "option-type-call"}`}>{item.right === "PUT" ? "Put" : item.right === "CALL" ? "Call" : "—"}</span></td><td>{item.strike === null ? "—" : `$${Number.parseFloat(item.strike).toLocaleString()}`}</td><td>{item.latest_open_interest?.toLocaleString() ?? "—"}</td><td className={item.open_interest_change === null ? "" : item.open_interest_change < 0 ? "negative" : "positive"}>{item.open_interest_change === null ? "—" : `${item.open_interest_change >= 0 ? "+" : ""}${item.open_interest_change.toLocaleString()}`}</td></tr>)}</tbody></table></div></section>}
    {contracts.length > 0 && <div className="oi-selector">
      <label>Underlying<select value={underlying} onChange={(event) => setUnderlying(event.target.value)}>{underlyings.map((value) => <option key={value}>{value}</option>)}</select></label>
      <fieldset><legend>Option type</legend><div className="oi-right-toggle"><button type="button" className={right === "CALL" ? "selected call" : "call"} onClick={() => setRight("CALL")}>Calls</button><button type="button" className={right === "PUT" ? "selected put" : "put"} onClick={() => setRight("PUT")}>Puts</button></div></fieldset>
      <label>Expiration<select value={expiry} onChange={(event) => setExpiry(event.target.value)}>{expirationChoices.map((value) => <option key={value.expiration} value={value.expiration}>{expirationLabel(value)}</option>)}</select></label>
      <div className="oi-contract-field"><span>Contract <small>OI change, then current OI</small></span><div className="oi-contract-list">{choices.length ? choices.map((item) => <button type="button" key={item.instrument} className={`${item.right === "PUT" ? "put" : "call"}${selected === item.instrument ? " selected" : ""}`} onClick={() => setSelected(item.instrument)}><span className="oi-contract-name"><strong>${Number.parseFloat(item.strike ?? "0").toLocaleString()}</strong><span>{item.instrument}</span></span><span className={`oi-contract-values ${item.open_interest_change !== null && item.open_interest_change < 0 ? "negative" : "positive"}`}><span>{changeText(item.open_interest_change)}</span><strong className="current-oi">{item.latest_open_interest === null ? "No OI sample" : `${item.latest_open_interest.toLocaleString()} current OI`}</strong></span></button>) : <p>No tracked {right === "CALL" ? "calls" : "puts"} for this expiration.</p>}</div></div>
    </div>}
    {error ? <p className="oi-message error-text">{error}</p> : loading ? <p className="oi-message">Loading open interest…</p> : !contracts.length ? <p className="oi-message">Add an option or an all-options chain to the watchlist first.</p> : !selected ? <p className="oi-message">Choose an expiration and option type with tracked contracts.</p> : !history.length ? <p className="oi-message">No daily sample has been collected yet. Collection runs after 9:45 a.m. New York time on trading days.</p> : <><div className="oi-summary"><span>Latest<strong>{latest?.open_interest.toLocaleString()}</strong></span><span>Daily change<strong className={change && change < 0 ? "negative" : "positive"}>{change === null ? "—" : `${change >= 0 ? "+" : ""}${change.toLocaleString()}`}</strong></span><span>Samples<strong>{history.length}</strong></span></div><div className="oi-chart" role="img" aria-label={`Open interest history for ${selected}`}><svg viewBox="0 0 900 340" preserveAspectRatio="none"><line x1="48" y1="296" x2="876" y2="296" className="oi-axis"/><polyline points={points} className="oi-line"/>{points.split(" ").map((point, index) => { const [cx, cy] = point.split(","); return <circle key={history[index].sample_date} cx={cx} cy={cy} r="4" className="oi-point"><title>{history[index].sample_date}: {history[index].open_interest.toLocaleString()}</title></circle>; })}</svg><div className="oi-labels"><span>{history[0].sample_date}</span><span>{Math.max(...values).toLocaleString()} max</span><span>{latest?.sample_date}</span></div></div></>}
  </article></section>;
}

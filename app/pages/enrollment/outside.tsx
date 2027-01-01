import { useCallback, useEffect, useRef, useState } from "react";
import Layout from "../../components/Layout";
import EnrollmentAgentNav from "../../components/EnrollmentAgentNav";
import { ErrorBox, Loading } from "../../components/ReportBits";
import api from "../../utils/api";
import { apiErrorMessage } from "../../utils/apiError";

// A REP that keeps its own enrollment and billing system: its file is checked,
// a manager approves once what its columns and status words mean, and the audit
// and the agent work on the loaded accounts.

interface Mapping {
  columns: Record<string, string>;
  statuses: Record<string, string | null>;
  rate_unit: "DOLLARS" | "CENTS" | null;
}
interface Page {
  map: (Mapping & { approved_by: string; approved_at: string }) | null;
  is_manager: boolean;
  fields: { key: string; label: string; needed: boolean; rate: boolean }[];
  statuses: { key: string; label: string }[];
  counts: { status: string; count: number }[];
  last_loaded: string | null;
  rejects: { customer_id: string; esi_id: string; company_name: string | null; reason_code: string | null; reason: string | null; meaning: string | null }[];
  rejects_total: number;
}
interface Report {
  rows: number;
  new: number;
  changed: number;
  same: number;
  left_out: number;
  not_in_file: number;
  problems: number;
  problem_list: { line: number; esi_id: string; reason: string }[];
}
interface Check {
  headings: string[];
  words: { word: string; count: number }[];
  map: Mapping;
  report: Report | null;
  problem: string | null;
  approved: boolean;
}

const URL = "/enrollment-engine/agent/outside";
const UPLOAD = { headers: { "Content-Type": "multipart/form-data" } };
const card = { background: "var(--ct-surface)", borderColor: "var(--ct-border-default)" };
const btn = "px-4 py-1.5 text-sm font-medium rounded-[var(--r-md)] disabled:opacity-50 transition-colors";
const primary = { background: "var(--accent-light)", color: "var(--accent-light-on-solid)" };
const secondary = { border: "1px solid var(--ct-border-default)", color: "var(--ct-text-primary)" };
const field = "w-full rounded-[var(--r-sm)] border px-2 py-1 text-sm";
const fieldLook = { background: "var(--ct-surface)", color: "var(--ct-text-primary)", borderColor: "var(--ct-border-default)" };
const strong = { color: "var(--ct-text-primary)" };
const muted = { color: "var(--ct-text-muted)" };
const day = (t: string) => new Date(t).toLocaleDateString("en-US");

export default function OutsideSystemPage() {
  const [page, setPage] = useState<Page | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [check, setCheck] = useState<Check | null>(null);
  const [map, setMap] = useState<Mapping | null>(null);
  const [changed, setChanged] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const picker = useRef<HTMLInputElement>(null);

  const refresh = useCallback(async () => {
    try {
      setPage((await api.get(URL)).data);
    } catch (e) {
      setError(apiErrorMessage(e, "Could not load the page"));
    }
  }, []);
  useEffect(() => { refresh(); }, [refresh]);

  function pick(f: File | null) {
    setFile(f);
    setCheck(null);
    setMap(null);
    setChanged(false);
    setError(null);
    setDone(null);
  }

  async function run(what: string, fallback: string, action: () => Promise<void>) {
    setBusy(what);
    setError(null);
    setDone(null);
    try {
      await action();
    } catch (e) {
      setError(apiErrorMessage(e, fallback));
    } finally {
      setBusy(null);
    }
  }

  async function runCheck(chosen: Mapping | null) {
    const form = new FormData();
    form.append("file", file!);
    if (chosen) form.append("mapping", JSON.stringify(chosen));
    const data: Check = (await api.post(`${URL}/check`, form, UPLOAD)).data;
    setCheck(data);
    setMap(data.map);
    setChanged(false);
  }

  const doCheck = () => run("check", "The check failed. If the file was changed, choose it again", () => runCheck(map));

  const approve = () => run("approve", "Could not save. Nothing was changed", async () => {
    // Words from earlier files keep their meaning although this file does not have them.
    await api.post(`${URL}/approve`, { ...map!, statuses: { ...(page?.map?.statuses || {}), ...map!.statuses } });
    await Promise.all([runCheck(null), refresh()]);
    setDone("Approved. Every later file is read this way.");
  });

  const load = () => run("load", "Loading failed. Nothing was saved", async () => {
    const form = new FormData();
    form.append("file", file!);
    form.append("expected", String(check!.report!.new + check!.report!.changed));
    const { data } = await api.post(`${URL}/load`, form, UPLOAD);
    pick(null);
    if (picker.current) picker.current.value = "";
    await refresh();
    setDone(`${data.new.toLocaleString()} new, ${data.changed.toLocaleString()} changed, ${data.same.toLocaleString()} the same, ${data.problems.toLocaleString()} left out.`);
  });

  const download = () => run("download", "Could not make the sheet", async () => {
    const { data } = await api.get(`${URL}/todo`, { responseType: "blob" });
    const link = document.createElement("a");
    link.href = window.URL.createObjectURL(data);
    link.download = "enrollment_to_do.xlsx";
    link.click();
    window.URL.revokeObjectURL(link.href);
  });

  function change(next: Partial<Mapping>) {
    setMap({ ...map!, ...next });
    setChanged(true);
  }

  const r = check?.report;
  const rates = !!map && !!page?.fields.some((f) => f.rate && map.columns[f.key]);

  return (
    <Layout title="Outside System">
      <EnrollmentAgentNav />
      <div className="space-y-4">
        {error && <ErrorBox msg={error} />}
        {done && (
          <div role="status" className="text-sm px-4 py-2 rounded-[var(--r-md)]" style={{ background: "var(--success-light-tint)", color: "var(--success-light)" }}>{done}</div>
        )}
        {!page ? !error && <Loading /> : (
          <>
            <div className="rounded-[var(--r-lg)] border p-4 space-y-3" style={card}>
              <p className="text-sm max-w-3xl" style={{ color: "var(--ct-text-secondary)" }}>
                For a REP that keeps its own enrollment and billing system. Upload its account list as .xlsx or .csv. The
                audit and the agent then work on these accounts; no batch or bill is made from them. The check saves nothing.
              </p>
              <div className="flex flex-wrap items-center gap-3">
                <input ref={picker} type="file" accept=".xlsx,.csv,.txt" aria-label="Account list" disabled={!!busy}
                  onChange={(e) => pick(e.target.files?.[0] || null)} className="text-sm" style={{ color: "var(--ct-text-secondary)" }} />
                <button onClick={doCheck} disabled={!file || !!busy} className={btn} style={check && !changed ? secondary : primary}>
                  {busy === "check" ? "Checking…" : check ? "Check again" : "Check file"}
                </button>
              </div>
            </div>

            {check && map && (
              <div className="rounded-[var(--r-lg)] border p-4 space-y-4" style={card}>
                <div>
                  <h2 className="text-sm font-semibold" style={strong}>What their columns and words mean</h2>
                  <p className="text-xs" style={muted}>
                    {check.approved && !changed
                      ? `Approved${page.map ? ` by ${page.map.approved_by} on ${day(page.map.approved_at)}` : ""}.`
                      : "Suggested by name only. Compare it with the file; a manager approves it."}
                  </p>
                </div>
                <div className="grid gap-x-6 gap-y-2 md:grid-cols-2 xl:grid-cols-3">
                  {page.fields.map((f) => (
                    <label key={f.key} className="grid grid-cols-2 items-center gap-2 text-sm" style={{ color: "var(--ct-text-secondary)" }}>
                      <span>{f.label}{f.needed && " (required)"}</span>
                      <select value={map.columns[f.key] || ""} className={field} style={fieldLook} disabled={!!busy}
                        onChange={(e) => change({ columns: { ...map.columns, [f.key]: e.target.value } })}>
                        <option value="">Not in the file</option>
                        {map.columns[f.key] && !check.headings.includes(map.columns[f.key]) && (
                          <option value={map.columns[f.key]}>{map.columns[f.key]}</option>
                        )}
                        {check.headings.map((h) => <option key={h}>{h}</option>)}
                      </select>
                    </label>
                  ))}
                  {rates && (
                    <label className="grid grid-cols-2 items-center gap-2 text-sm" style={{ color: "var(--ct-text-secondary)" }}>
                      <span>Rates are in (required)</span>
                      <select value={map.rate_unit || ""} className={field} style={fieldLook} disabled={!!busy}
                        onChange={(e) => change({ rate_unit: (e.target.value || null) as Mapping["rate_unit"] })}>
                        <option value="">Choose</option>
                        <option value="DOLLARS">Dollars per kWh (0.0999)</option>
                        <option value="CENTS">Cents per kWh (9.99)</option>
                      </select>
                    </label>
                  )}
                </div>
                {check.words.length > 0 && (
                  <div>
                    <h3 className="text-sm font-semibold mb-2" style={strong}>Status words in this file</h3>
                    <div className="grid gap-x-6 gap-y-2 md:grid-cols-2">
                      {check.words.map((w) => (
                        <label key={w.word} className="grid grid-cols-2 items-center gap-2 text-sm" style={{ color: "var(--ct-text-secondary)" }}>
                          <span>{w.word} <span style={muted}>({w.count.toLocaleString()})</span></span>
                          <select value={map.statuses[w.word] || ""} className={field} style={fieldLook} disabled={!!busy}
                            onChange={(e) => change({ statuses: { ...map.statuses, [w.word]: e.target.value || null } })}>
                            <option value="">Choose</option>
                            {page.statuses.map((s) => <option key={s.key} value={s.key}>{s.label}</option>)}
                          </select>
                        </label>
                      ))}
                    </div>
                  </div>
                )}
                {check.problem && !changed && <p className="text-sm" style={{ color: "var(--danger-light)" }}>{check.problem}</p>}
                {changed && <p className="text-sm" style={muted}>Check again to see what this changes.</p>}
                {!check.approved && !changed && r && (
                  page.is_manager
                    ? <button onClick={approve} disabled={!!busy} className={btn} style={primary}>{busy === "approve" ? "Saving…" : "Approve"}</button>
                    : <p className="text-sm" style={muted}>A manager has to approve this before the file can be loaded.</p>
                )}
              </div>
            )}

            {r && !changed && (
              <div className="rounded-[var(--r-lg)] border p-4 space-y-3" style={card}>
                <h2 className="text-sm font-semibold" style={strong}>What loading will do</h2>
                <dl className="text-sm space-y-1 max-w-md" style={{ color: "var(--ct-text-secondary)" }}>
                  {([["New accounts", r.new], ["Changed accounts", r.changed], ["The same as before", r.same],
                    ["Loaded before, not in this file (kept)", r.not_in_file], ["Left out by their status", r.left_out],
                    ["Rows with a problem (left out)", r.problems]] as [string, number][]).map(([label, n]) => (
                    <div key={label} className="flex justify-between gap-4"><dt>{label}</dt><dd className="tabular-nums font-medium">{n.toLocaleString()}</dd></div>
                  ))}
                </dl>
                {r.problem_list.length > 0 && (
                  <ul className="text-xs space-y-1" style={{ color: "var(--ct-text-secondary)" }}>
                    {r.problem_list.map((p, i) => <li key={i}>Line {p.line}, <span className="font-mono">{p.esi_id || "no ESI ID"}</span>: {p.reason}</li>)}
                  </ul>
                )}
                {r.problems > r.problem_list.length && <p className="text-xs" style={muted}>First {r.problem_list.length} of {r.problems.toLocaleString()} shown.</p>}
                {check!.approved && r.rows > 0 && (
                  <button onClick={load} disabled={!!busy} className={btn} style={primary}>
                    {busy === "load" ? "Loading…" : `Load ${r.rows.toLocaleString()} accounts`}
                  </button>
                )}
              </div>
            )}

            <div className="rounded-[var(--r-lg)] border p-4 space-y-3" style={card}>
              <h2 className="text-sm font-semibold" style={strong}>Loaded accounts</h2>
              {!page.last_loaded ? <p className="text-sm" style={muted}>Nothing has been loaded yet.</p> : (
                <>
                  <p className="text-sm" style={{ color: "var(--ct-text-secondary)" }}>
                    Last file on {day(page.last_loaded)}. {page.counts.map((c) => `${c.status}: ${c.count.toLocaleString()}`).join(" · ")}
                  </p>
                  <div className="flex flex-wrap items-center gap-3">
                    <button onClick={download} disabled={!!busy} className={btn} style={secondary}>
                      {busy === "download" ? "Preparing…" : "Download to-do sheet"}
                    </button>
                    <span className="text-xs" style={muted}>Rejects, audit differences and callers&apos; requests, with their own column names.</span>
                  </div>
                </>
              )}
              {page.rejects.length > 0 && (
                <div className="overflow-x-auto">
                  <h3 className="text-sm font-semibold mb-2" style={strong}>Rejected by ERCOT</h3>
                  <table className="min-w-full text-xs" style={{ color: "var(--ct-text-secondary)" }}>
                    <thead><tr>{["Customer", "ESI ID", "ERCOT's reason", "What it means"].map((h) => (
                      <th key={h} className="px-2 py-1 text-left font-medium" style={muted}>{h}</th>))}</tr></thead>
                    <tbody>
                      {page.rejects.map((x) => (
                        <tr key={`${x.customer_id}:${x.esi_id}`} className="border-t align-top" style={{ borderColor: "var(--ct-border-subtle)" }}>
                          <td className="px-2 py-1">{x.company_name || "No name"} ({x.customer_id})</td>
                          <td className="px-2 py-1 font-mono">{x.esi_id}</td>
                          <td className="px-2 py-1">{[x.reason_code, x.reason].filter(Boolean).join(" ") || "None given"}</td>
                          <td className="px-2 py-1">{x.meaning || "Not taught in the rulebook yet"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  {page.rejects_total > page.rejects.length && <p className="text-xs mt-2" style={muted}>First {page.rejects.length} of {page.rejects_total.toLocaleString()} shown.</p>}
                </div>
              )}
            </div>
          </>
        )}
      </div>
    </Layout>
  );
}

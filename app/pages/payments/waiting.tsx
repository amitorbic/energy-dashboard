import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import Layout from "../../components/Layout";
import {
  Dialog, HistoryDialog, Notice, PaymentTabs, ReasonDialog, day, errorText, inputClass, inputStyle,
  mainButton, mainButtonStyle, money, plainButton, plainButtonStyle,
} from "../../components/PaymentParts";
import SplitDialog, { type Split } from "../../components/SplitDialog";
import api from "../../utils/api";

interface Home { customer_id: string; esi_id: string; status: string; name: string | null }
interface Row {
  id: number; customer_id: string | null; esi_id: string | null; customer_name: string | null;
  amount: number | null; payment_date: string | null; received_date: string; method: string;
  reference_number: string | null; notes: string | null; source: string; entered_by: string;
  home: Home | null; choices: Home[]; suggested_customer_id: string | null; flags: string[];
  duplicate_of: { where: string; id: number } | null; due_date: string | null; due: "past" | "soon" | null;
  ready: boolean; person_only: string | null; split: Split | null;
}
interface Counts { waiting: number; ready: number; needs_check: number; amount: number }
interface LastRun {
  started_at: string; posted_count: number; posted_amount: number; left_count: number;
  left_reasons: Record<string, number>; status: string; problem: string | null;
}
interface Skipped { id: number; reason: string }

const PAGE = 100;
const VIEWS = [["all", "All"], ["ready", "Ready to post"], ["check", "Needs a check"], ["removed", "Removed"]];
const METHODS = ["ACH", "CC", "CHECK", "WIRE", "OTHER"];
const words = (s: string) => s.replace(/_/g, " ").toLowerCase();
const customerOf = (r: Row) => r.customer_id || r.suggested_customer_id;

function EditDialog({ row, onClose, onSaved }: { row: Row; onClose: () => void; onSaved: () => void }) {
  const start = {
    customer_id: row.customer_id ?? "", esi_id: row.esi_id ?? "",
    amount: row.amount == null ? "" : String(row.amount), payment_date: row.payment_date?.slice(0, 10) ?? "",
    received_date: row.received_date.slice(0, 10), method: row.method,
    reference_number: row.reference_number ?? "", notes: row.notes ?? "",
  };
  const [v, setV] = useState(start);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  // Only what the person changed is sent.
  const changed = Object.fromEntries(
    (Object.keys(start) as (keyof typeof start)[]).filter((k) => v[k].trim() !== start[k])
      .map((k) => [k, v[k].trim() || null]));

  const save = async () => {
    setBusy(true);
    try {
      await api.patch(`/payments/waiting/${row.id}`, changed);
      onSaved();
    } catch (e) {
      setError(errorText(e));
      setBusy(false);
    }
  };
  const field = (k: keyof typeof start, label: string, type = "text") => (
    <label className="text-xs font-medium block" style={{ color: "var(--ct-text-secondary)" }}>
      {label}
      <input type={type} step={type === "number" ? "0.01" : undefined} value={v[k]}
        onChange={(e) => setV({ ...v, [k]: e.target.value })}
        className={`${inputClass} w-full mt-1 font-normal`} style={inputStyle} />
    </label>
  );

  return (
    <Dialog title="Edit waiting payment">
      <div className="grid grid-cols-2 gap-3">
        {field("customer_id", "Customer ID")}
        {field("esi_id", "ESI ID")}
        {field("amount", "Amount", "number")}
        <label className="text-xs font-medium block" style={{ color: "var(--ct-text-secondary)" }}>
          Method
          <select value={v.method} onChange={(e) => setV({ ...v, method: e.target.value })}
            className={`${inputClass} w-full mt-1 font-normal`} style={inputStyle}>
            {METHODS.map((m) => <option key={m}>{m}</option>)}
          </select>
        </label>
        {field("payment_date", "Payment date", "date")}
        {field("received_date", "Received date", "date")}
        {field("reference_number", "Reference")}
        {field("notes", "Notes")}
      </div>
      {error && <p role="alert" className="text-sm" style={{ color: "var(--danger-light)" }}>{error}</p>}
      <div className="flex gap-2 justify-end">
        <button onClick={onClose} disabled={busy} className={plainButton} style={plainButtonStyle}>Cancel</button>
        <button onClick={save} disabled={busy || !Object.keys(changed).length} className={mainButton} style={mainButtonStyle}>
          {busy ? "Saving..." : "Save"}
        </button>
      </div>
    </Dialog>
  );
}

function LastRunLine({ run }: { run: LastRun | null }) {
  const reasons = Object.entries(run?.left_reasons ?? {});
  return (
    <div className="mb-4 text-sm" style={{ color: "var(--ct-text-muted)" }}>
      {!run ? <p>Daily posting has not run yet.</p> : (
        <>
          {run.problem && <Notice kind="bad">{run.problem}. Ready payments can still be posted here.</Notice>}
          <p>
            Daily posting, {new Date(run.started_at).toLocaleString()}:{" "}
            {run.status === "running" ? "started, not finished yet" : (
              <>{run.posted_count} posted ({money(run.posted_amount)}), {run.left_count} left for a person</>
            )}
          </p>
          {reasons.length > 0 && <p className="text-xs">{reasons.map(([why, n]) => `${why}: ${n}`).join(" · ")}</p>}
        </>
      )}
    </div>
  );
}

export default function PaymentsWaitingPage() {
  const [view, setView] = useState("all");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(0);
  const [rows, setRows] = useState<Row[]>([]);
  const [total, setTotal] = useState(0);
  const [counts, setCounts] = useState<Counts | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [picked, setPicked] = useState<Set<number>>(new Set());
  const [posting, setPosting] = useState(false);
  const [posted, setPosted] = useState<{ count: number; skipped: Skipped[] } | null>(null);
  const [lastRun, setLastRun] = useState<LastRun | null | undefined>();   // undefined: not known
  const [dialog, setDialog] = useState<{ kind: "edit" | "remove" | "duplicate" | "history" | "split"; row: Row } | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const { data } = await api.get("/payments/waiting", {
        params: { show: view, search: search || undefined, offset: page * PAGE, limit: PAGE },
      });
      // Posting or removing the last rows of the last page leaves it empty.
      if (!data.results.length && page > 0) return setPage(0);
      setRows(data.results);
      setTotal(data.total);
      if (view !== "removed") setCounts(data.counts);
      setPicked(new Set());
      setError("");
    } catch (e) {
      setError(errorText(e));
    } finally {
      setLoading(false);
    }
  }, [view, search, page]);

  useEffect(() => {
    const t = setTimeout(load, 250);
    return () => clearTimeout(t);
  }, [load]);

  useEffect(() => {
    api.get("/payments/waiting/last-run").then(({ data }) => setLastRun(data)).catch((e) => setError(errorText(e)));
  }, []);

  const ready = rows.filter((r) => r.ready);
  const pickedRows = ready.filter((r) => picked.has(r.id));
  const removed = view === "removed";

  const post = async (list: Row[]) => {
    setPosting(true);
    setPosted(null);
    try {
      // The customer ID sent is the one on the screen: that is what is approved.
      const { data } = await api.post("/payments/waiting/post", {
        items: list.map((r) => ({ id: r.id, customer_id: customerOf(r) })),
      });
      await load();
      setPosted({ count: data.posted.length, skipped: data.skipped });
    } catch (e) {
      setError(errorText(e));
    } finally {
      setPosting(false);
    }
  };

  const choose = async (r: Row, customer_id: string) => {
    try {
      await api.patch(`/payments/waiting/${r.id}`, { customer_id });
      await load();
    } catch (e) {
      setError(errorText(e));
    }
  };

  const done = () => { setDialog(null); load(); };
  const about = (r: Row) => (
    <>
      <p className="font-medium" style={{ color: "var(--ct-text-primary)" }}>
        {r.home?.name || r.customer_name || customerOf(r) || r.esi_id || "No customer"}
      </p>
      <p>{money(r.amount)}, paid {day(r.payment_date)}, {r.method}</p>
    </>
  );
  const link = "text-xs hover:underline";

  return (
    <Layout title="Payments">
      <PaymentTabs />
      {lastRun !== undefined && <LastRunLine run={lastRun} />}
      {error && <Notice kind="bad">{error}</Notice>}
      {posted && (
        <Notice kind={posted.skipped.length ? "bad" : "good"}>
          <p>{posted.count} posted{posted.skipped.length ? `, ${posted.skipped.length} not posted:` : "."}</p>
          {posted.skipped.map((s) => <p key={s.id} className="text-xs">Payment {s.id}: {s.reason}</p>)}
        </Notice>
      )}

      <div className="rounded-[var(--r-lg)] border px-5 py-3 mb-4 flex flex-wrap items-center gap-3 text-sm"
        style={{ background: "var(--ct-surface)", borderColor: "var(--ct-border-default)" }}>
        {VIEWS.map(([k, label]) => {
          const n = counts && { all: counts.waiting, ready: counts.ready, check: counts.needs_check }[k];
          return (
            <button key={k} aria-pressed={view === k} onClick={() => { setView(k); setPage(0); }}
              className="px-3 py-1.5 text-sm rounded-[var(--r-sm)] font-medium"
              style={view === k ? { background: "var(--accent-light-tint)", color: "var(--accent-light)" }
                : { color: "var(--ct-text-muted)" }}>
              {label}{n != null ? ` (${n})` : ""}
            </button>
          );
        })}
        <input value={search} onChange={(e) => { setSearch(e.target.value); setPage(0); }}
          placeholder="Customer, ESI ID or reference" aria-label="Search waiting payments"
          className={`${inputClass} w-60`} style={inputStyle} />
        {counts && <span style={{ color: "var(--ct-text-muted)" }}>{money(counts.amount)} waiting</span>}
        <div className="ml-auto flex gap-2">
          <Link href="/payments/upload" className={plainButton} style={plainButtonStyle}>Upload sheet</Link>
          <button onClick={() => post(pickedRows)} disabled={!pickedRows.length || posting}
            className={mainButton} style={mainButtonStyle}>
            {posting ? "Posting..." : pickedRows.length
              ? `Post ${pickedRows.length} (${money(pickedRows.reduce((s, r) => s + (r.amount ?? 0), 0))})` : "Post"}
          </button>
        </div>
      </div>

      <div className="rounded-[var(--r-lg)] border overflow-x-auto"
        style={{ background: "var(--ct-surface)", borderColor: "var(--ct-border-default)" }}>
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b text-xs uppercase tracking-wide text-left"
              style={{ background: "var(--ct-surface-hover)", borderColor: "var(--ct-border-default)", color: "var(--ct-text-muted)" }}>
              <th className="px-4 py-3">
                <input type="checkbox" aria-label="Select all ready payments on this page" disabled={!ready.length}
                  checked={ready.length > 0 && pickedRows.length === ready.length}
                  onChange={(e) => setPicked(new Set(e.target.checked ? ready.map((r) => r.id) : []))} />
              </th>
              <th className="px-4 py-3 font-medium">Customer ID</th>
              <th className="px-4 py-3 font-medium">Customer</th>
              <th className="px-4 py-3 font-medium">ESI ID</th>
              <th className="px-4 py-3 font-medium text-right">Amount</th>
              <th className="px-4 py-3 font-medium">Paid</th>
              <th className="px-4 py-3 font-medium">Method / reference</th>
              <th className="px-4 py-3 font-medium">Due</th>
              <th className="px-4 py-3 font-medium">Check</th>
              <th className="px-4 py-3"></th>
            </tr>
          </thead>
          <tbody>
            {!rows.length && (
              <tr><td colSpan={10} className="py-16 text-center" style={{ color: "var(--ct-text-muted)" }}>
                {loading ? "Loading..." : removed ? "Nothing was removed" : "No payments here"}
              </td></tr>
            )}
            {rows.map((r) => (
              <tr key={r.id} className="border-b last:border-0 align-top"
                style={{ borderColor: "var(--ct-border-subtle)", color: "var(--ct-text-secondary)" }}>
                <td className="px-4 py-3">
                  <input type="checkbox" aria-label={`Select payment ${r.id}`} disabled={!r.ready} checked={picked.has(r.id)}
                    onChange={() => setPicked((p) => {
                      const n = new Set(p);
                      if (!n.delete(r.id)) n.add(r.id);
                      return n;
                    })} />
                </td>
                <td className="px-4 py-3">
                  {customerOf(r) ? (
                    <>
                      <span className="font-mono text-xs" style={{ color: "var(--ct-text-primary)" }}>{customerOf(r)}</span>
                      {!r.customer_id && <p className="text-xs" style={{ color: "var(--ct-text-muted)" }}>suggested from ESI ID</p>}
                    </>
                  ) : r.choices.length ? (
                    <select value="" onChange={(e) => choose(r, e.target.value)} aria-label={`Choose the customer for payment ${r.id}`}
                      className={inputClass} style={inputStyle}>
                      <option value="" disabled>Choose customer</option>
                      {r.choices.map((h) => (
                        <option key={h.customer_id} value={h.customer_id}>
                          {h.customer_id}, {h.name || "no name"} ({words(h.status)})
                        </option>
                      ))}
                    </select>
                  ) : "—"}
                </td>
                <td className="px-4 py-3" style={{ color: "var(--ct-text-primary)" }}>
                  {r.home?.name || r.customer_name || "—"}
                  {r.home && r.home.status !== "active" &&
                    <p className="text-xs" style={{ color: "var(--ct-text-muted)" }}>{words(r.home.status)}</p>}
                </td>
                <td className="px-4 py-3 font-mono text-xs">{r.esi_id || r.home?.esi_id || "—"}</td>
                <td className="px-4 py-3 text-right font-semibold" style={{ color: "var(--ct-text-primary)" }}>{money(r.amount)}</td>
                <td className="px-4 py-3 whitespace-nowrap">{day(r.payment_date)}</td>
                <td className="px-4 py-3">{r.method}<p className="text-xs">{r.reference_number}</p></td>
                <td className="px-4 py-3 whitespace-nowrap"
                  style={r.due ? { color: r.due === "past" ? "var(--danger-light)" : "var(--amber-light)" } : undefined}>
                  {day(r.due_date)}{r.due === "past" && <p className="text-xs">past due</p>}
                </td>
                <td className="px-4 py-3 text-xs max-w-[240px]">
                  {r.flags.map((f) => <p key={f} style={{ color: "var(--danger-light)" }}>{f}</p>)}
                  {r.duplicate_of && (
                    <button onClick={() => setDialog({ kind: "duplicate", row: r })} className={link} style={{ color: "var(--accent-light)" }}>
                      Not a duplicate
                    </button>
                  )}
                  {r.split?.reason && <p style={{ color: "var(--amber-light)" }}>{r.split.reason}</p>}
                  {r.ready && <span style={{ color: "var(--success-light)" }}>
                    ready{r.split && `, across ${r.split.meters.filter((m) => m.share > 0).length} meters`}
                  </span>}
                  {r.ready && r.person_only &&
                    <p style={{ color: "var(--ct-text-muted)" }}>{r.person_only}: daily posting leaves it for a person</p>}
                </td>
                <td className="px-4 py-3 whitespace-nowrap space-x-3" style={{ color: "var(--ct-text-muted)" }}>
                  {r.split && <button onClick={() => setDialog({ kind: "split", row: r })} className={link}
                    style={{ color: "var(--accent-light)" }}>Split</button>}
                  {!removed && <button onClick={() => setDialog({ kind: "edit", row: r })} className={link}>Edit</button>}
                  {!removed && <button onClick={() => setDialog({ kind: "remove", row: r })} className={link}>Remove</button>}
                  <button onClick={() => setDialog({ kind: "history", row: r })} className={link}>History</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {total > PAGE && (
          <div className="border-t px-4 py-3 flex items-center gap-3 text-sm"
            style={{ borderColor: "var(--ct-border-default)", color: "var(--ct-text-muted)" }}>
            {page * PAGE + 1}–{Math.min((page + 1) * PAGE, total)} of {total.toLocaleString()}
            <button disabled={!page} onClick={() => setPage(page - 1)} className={plainButton} style={plainButtonStyle}>Previous</button>
            <button disabled={(page + 1) * PAGE >= total} onClick={() => setPage(page + 1)} className={plainButton} style={plainButtonStyle}>Next</button>
          </div>
        )}
      </div>

      {dialog?.kind === "edit" && <EditDialog row={dialog.row} onClose={() => setDialog(null)} onSaved={done} />}
      {dialog?.kind === "split" && dialog.row.split && (
        <SplitDialog id={dialog.row.id} customerId={customerOf(dialog.row) ?? ""} amount={dialog.row.amount ?? 0}
          split={dialog.row.split} onClose={done}
          onPosted={() => { done(); setPosted({ count: 1, skipped: [] }); }} />
      )}
      {dialog?.kind === "history" && <HistoryDialog query={`waiting_id=${dialog.row.id}`} onClose={() => setDialog(null)} />}
      {dialog?.kind === "remove" && (
        <ReasonDialog title="Remove this payment?" about={about(dialog.row)} button="Remove"
          effect="It will not be posted to anyone. It stays in the Removed view with your reason."
          onClose={() => setDialog(null)}
          onRun={async (reason) => { await api.post(`/payments/waiting/${dialog.row.id}/remove`, { reason }); done(); }} />
      )}
      {dialog?.kind === "duplicate" && (
        <ReasonDialog title="Not a duplicate?" about={about(dialog.row)} button="Not a duplicate"
          effect={dialog.row.flags.find((f) => f.includes("duplicate")) ?? ""}
          onClose={() => setDialog(null)}
          onRun={async (reason) => { await api.post(`/payments/waiting/${dialog.row.id}/not-duplicate`, { reason }); done(); }} />
      )}
    </Layout>
  );
}

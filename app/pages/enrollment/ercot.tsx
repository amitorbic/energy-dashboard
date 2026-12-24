import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import Layout from "../../components/Layout";
import api from "../../utils/api";

interface ErcotResponse {
  id: number;
  tran_type: string;
  esi_id: string;
  effective_date: string | null;
  reason_code: string | null;
  reason: string | null;
  status: string;
  result_note: string | null;
  customer_id: string | null;
  recorded_by: string | null;
  received_at: string | null;
}

interface Leaving {
  id: number;
  esi_id: string;
  customer_id: string;
  company_name: string | null;
  service_end: string | null;
  invoice_number: string | null;
  can_close: boolean;
  waiting_for: string | null;
}

const TYPES: Record<string, string> = {
  accept: "Enrollment accepted",
  reject: "Enrollment rejected",
  complete: "Service started",
  enrollment_cancelled: "Enrollment cancelled",
  switch_away: "Customer switched to another REP",
  move_out: "Customer moved out",
  leave_cancelled: "Switch or move-out cancelled",
};
const DATE_NEEDED = new Set(["complete", "switch_away", "move_out"]);
const DATE_LABEL: Record<string, string> = {
  complete: "Service start date",
  switch_away: "Last day of service",
  move_out: "Last day of service",
};
const STATUS: Record<string, string> = { applied: "Applied", needs_review: "Needs review", dismissed: "Dismissed", duplicate: "Duplicate" };
const EMPTY = { tran_type: "accept", esi_id: "", effective_date: "", tracking_no: "", reason_code: "", reason: "" };

function EnrollmentNav() {
  const links = [
    { label: "Pending Enrollment", href: "/enrollment" },
    { label: "Batch History", href: "/enrollment/batches" },
    { label: "ERCOT Responses", href: "/enrollment/ercot" },
    { label: "Existing Customers", href: "/enrollment/existing" },
    { label: "Master Accounts", href: "/enrollment/masters" },
    { label: "Agent", href: "/enrollment/agent" },
  ];
  return (
    <div className="flex gap-1 border-b mb-5" style={{ borderColor: "var(--ct-border-default)" }}>
      {links.map((l) => (
        <Link
          key={l.href}
          href={l.href}
          className="px-4 py-2 text-sm font-medium rounded-t transition-colors -mb-px"
          style={
            l.href === "/enrollment/ercot"
              ? { background: "var(--ct-surface)", borderLeft: "1px solid var(--ct-border-default)", borderRight: "1px solid var(--ct-border-default)", borderTop: "1px solid var(--ct-border-default)", borderBottom: "1px solid var(--ct-surface)", color: "var(--accent-light)" }
              : { color: "var(--ct-text-muted)" }
          }
        >
          {l.label}
        </Link>
      ))}
    </div>
  );
}

const card = { background: "var(--ct-surface)", borderColor: "var(--ct-border-default)" };
const field = { background: "var(--ct-surface)", color: "var(--ct-text-primary)", borderColor: "var(--ct-border-default)" };
const fieldCls = "rounded-[var(--r-sm)] px-2 py-1.5 text-sm border focus:outline-none focus:border-[var(--accent-light)]";
const btn = "px-3 py-1.5 text-sm font-medium whitespace-nowrap rounded-[var(--r-md)] disabled:opacity-50 transition-colors";
const primary = { background: "var(--accent-light)", color: "var(--accent-light-on-solid)" };
const secondary = { border: "1px solid var(--ct-border-default)", color: "var(--ct-text-primary)" };

function message(e: any, fallback: string): string {
  const d = e?.response?.data?.detail;
  return typeof d === "string" ? d : fallback;
}

function Table({ heads, children }: { heads: string[]; children: React.ReactNode }) {
  return (
    <div className="overflow-x-auto rounded-[var(--r-lg)] border" style={{ borderColor: "var(--ct-border-default)" }}>
      <table className="min-w-full text-xs" style={{ color: "var(--ct-text-secondary)", background: "var(--ct-surface)" }}>
        <thead className="border-b" style={{ background: "var(--ct-surface-hover)", borderColor: "var(--ct-border-default)" }}>
          <tr>
            {heads.map((h) => (
              <th key={h} className="px-3 py-2 text-left font-medium uppercase tracking-wider whitespace-nowrap" style={{ color: "var(--ct-text-muted)" }}>{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>{children}</tbody>
      </table>
    </div>
  );
}

function Heading({ title, note }: { title: string; note: string }) {
  return (
    <div>
      <h2 className="text-sm font-semibold uppercase tracking-wide" style={{ color: "var(--ct-text-primary)" }}>{title}</h2>
      <p className="text-xs" style={{ color: "var(--ct-text-muted)" }}>{note}</p>
    </div>
  );
}

function ReviewRow({ r, onDone }: { r: ErcotResponse; onDone: (error?: string) => void }) {
  const [day, setDay] = useState(r.effective_date || "");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);

  async function send(action: "retry" | "dismiss") {
    setBusy(true);
    try {
      const body = action === "retry" ? { effective_date: day || null } : { note };
      const { data } = await api.post(`/enrollment-engine/ercot-responses/${r.id}/${action}`, body);
      onDone(action === "retry" && data.status === "needs_review" ? `Still not applied. ${data.note}` : undefined);
    } catch (e: any) {
      onDone(message(e, "Could not save"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <tr className="border-b align-top" style={{ borderColor: "var(--ct-border-subtle)" }}>
      <td className="px-3 py-2 font-mono whitespace-nowrap">{r.esi_id}</td>
      <td className="px-3 py-2">{TYPES[r.tran_type] || r.tran_type}</td>
      <td className="px-3 py-2" style={{ color: "var(--amber-light)" }}>{r.result_note}</td>
      <td className="px-3 py-2">
        <div className="flex gap-2">
          <input aria-label="Effective date" type="date" value={day} onChange={(e) => setDay(e.target.value)} className={fieldCls} style={field} />
          <button onClick={() => send("retry")} disabled={busy} className={btn} style={primary}>Try again</button>
        </div>
      </td>
      <td className="px-3 py-2">
        <div className="flex gap-2">
          <input aria-label="Reason to dismiss" placeholder="Reason" value={note} onChange={(e) => setNote(e.target.value)} className={fieldCls} style={field} />
          <button onClick={() => send("dismiss")} disabled={busy || !note.trim()} className={btn} style={secondary}>Dismiss</button>
        </div>
      </td>
    </tr>
  );
}

export default function ErcotResponsesPage() {
  const [form, setForm] = useState(EMPTY);
  const [review, setReview] = useState<ErcotResponse[]>([]);
  const [waiting, setWaiting] = useState(0);
  const [history, setHistory] = useState<ErcotResponse[]>([]);
  const [leaving, setLeaving] = useState<Leaving[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [open, all, going] = await Promise.all([
        api.get("/enrollment-engine/ercot-responses", { params: { status: "needs_review" } }),
        api.get("/enrollment-engine/ercot-responses", { params: { limit: 50 } }),
        api.get("/enrollment-engine/going-final"),
      ]);
      setReview(open.data.responses);
      setWaiting(open.data.needs_review);
      setHistory(all.data.responses);
      setLeaving(going.data.customers);
    } catch (e: any) {
      setError(message(e, "Could not load the page"));
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const set = (k: keyof typeof EMPTY) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) =>
    setForm((f) => ({ ...f, [k]: e.target.value }));

  async function record(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      const response = Object.fromEntries(Object.entries(form).map(([k, v]) => [k, v.trim() || null]));
      const { data } = await api.post("/enrollment-engine/ercot-responses", { responses: [response] });
      const r = data.results[0];
      if (r.status === "needs_review") setError(`Saved, but not applied: ${r.note}`);
      else setDone(r.status === "duplicate" ? "Already recorded. Nothing changed." : r.note);
      setForm({ ...EMPTY, tran_type: form.tran_type });
      await load();
    } catch (err: any) {
      setError(message(err, "Could not save the response"));
    } finally {
      setBusy(false);
    }
  }

  async function close() {
    const n = leaving.filter((x) => x.can_close).length;
    if (!window.confirm(`Close ${n} account${n === 1 ? "" : "s"}? Their contracts are closed too.`)) return;
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      const { data } = await api.post("/enrollment-engine/going-final/close");
      setDone(`${data.closed} account${data.closed === 1 ? "" : "s"} closed.`);
      await load();
    } catch (e: any) {
      setError(message(e, "Could not close the accounts"));
    } finally {
      setBusy(false);
    }
  }

  async function reviewed(problem?: string) {
    setDone(null);
    setError(problem || null);
    await load();
  }

  const ready = leaving.filter((x) => x.can_close).length;
  const withReason = form.tran_type === "reject" || form.tran_type === "enrollment_cancelled";

  return (
    <Layout title="ERCOT Responses">
      <div className="space-y-6">
        <EnrollmentNav />

        <form onSubmit={record} className="rounded-[var(--r-lg)] border p-4 space-y-3" style={card}>
          <Heading title="Record a response" note="What ERCOT answered for one ESI ID. It is applied to the enrollment right away." />
          <div className="flex flex-wrap gap-3 items-end text-xs" style={{ color: "var(--ct-text-muted)" }}>
            <label className="flex flex-col gap-1">Response
              <select value={form.tran_type} onChange={set("tran_type")} className={fieldCls} style={field}>
                {Object.entries(TYPES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </select>
            </label>
            <label className="flex flex-col gap-1">ESI ID
              <input required value={form.esi_id} onChange={set("esi_id")} className={`${fieldCls} font-mono w-56`} style={field} />
            </label>
            <label className="flex flex-col gap-1">{DATE_LABEL[form.tran_type] || "Effective date (optional)"}
              <input type="date" required={DATE_NEEDED.has(form.tran_type)} value={form.effective_date} onChange={set("effective_date")} className={fieldCls} style={field} />
            </label>
            <label className="flex flex-col gap-1">Tracking no. (optional)
              <input value={form.tracking_no} onChange={set("tracking_no")} className={fieldCls} style={field} />
            </label>
            {withReason && (
              <>
                <label className="flex flex-col gap-1">Reason code
                  <input value={form.reason_code} onChange={set("reason_code")} className={`${fieldCls} w-24`} style={field} />
                </label>
                <label className="flex flex-col gap-1">Reason
                  <input value={form.reason} onChange={set("reason")} className={fieldCls} style={field} />
                </label>
              </>
            )}
            <button type="submit" disabled={busy} className={btn} style={primary}>{busy ? "Saving…" : "Save"}</button>
          </div>
        </form>

        {error && <div role="alert" className="text-sm px-4 py-2 rounded-[var(--r-md)]" style={{ background: "var(--danger-light-tint)", color: "var(--danger-light)" }}>{error}</div>}
        {done && <div role="status" className="text-sm px-4 py-2 rounded-[var(--r-md)]" style={{ background: "var(--success-light-tint)", color: "var(--success-light)" }}>{done}</div>}

        {review.length > 0 && (
          <section className="space-y-2">
            <Heading title={`Needs review (${waiting})`} note="Saved but not applied. Correct the date and try again, or dismiss it with a reason." />
            <Table heads={["ESI ID", "Response", "Why it was not applied", "Try again", "Dismiss"]}>
              {review.map((r) => <ReviewRow key={r.id} r={r} onDone={reviewed} />)}
            </Table>
          </section>
        )}

        <section className="space-y-2">
          <div className="flex items-center justify-between gap-4">
            <Heading title={`Going final (${leaving.length})`} note="Customers who left. An account closes once its final bill is posted and no usage is left to bill." />
            {ready > 0 && <button onClick={close} disabled={busy} className={btn} style={primary}>{`Close ${ready} ready`}</button>}
          </div>
          {leaving.length === 0 ? (
            <p className="text-sm" style={{ color: "var(--ct-text-muted)" }}>No customers are going final.</p>
          ) : (
            <Table heads={["Customer ID", "Company", "ESI ID", "Service ends", "Final bill", "Waiting for"]}>
              {leaving.map((x) => (
                <tr key={x.id} className="border-b" style={{ borderColor: "var(--ct-border-subtle)" }}>
                  <td className="px-3 py-2 font-mono">{x.customer_id}</td>
                  <td className="px-3 py-2">{x.company_name || "—"}</td>
                  <td className="px-3 py-2 font-mono whitespace-nowrap">{x.esi_id}</td>
                  <td className="px-3 py-2 whitespace-nowrap">{x.service_end || "—"}</td>
                  <td className="px-3 py-2">{x.invoice_number || "—"}</td>
                  <td className="px-3 py-2">{x.can_close ? "Ready to close" : x.waiting_for}</td>
                </tr>
              ))}
            </Table>
          )}
        </section>

        <section className="space-y-2">
          <Heading title="Latest responses" note="The last 50 recorded." />
          {history.length === 0 ? (
            <p className="text-sm" style={{ color: "var(--ct-text-muted)" }}>Nothing recorded yet.</p>
          ) : (
            <Table heads={["Recorded", "ESI ID", "Response", "Date", "Result", "Note", "By"]}>
              {history.map((r) => (
                <tr key={r.id} className="border-b" style={{ borderColor: "var(--ct-border-subtle)" }}>
                  <td className="px-3 py-2 whitespace-nowrap">{r.received_at?.replace("T", " ").slice(0, 16)}</td>
                  <td className="px-3 py-2 font-mono whitespace-nowrap">{r.esi_id}</td>
                  <td className="px-3 py-2">{TYPES[r.tran_type] || r.tran_type}</td>
                  <td className="px-3 py-2 whitespace-nowrap">{r.effective_date || "—"}</td>
                  <td className="px-3 py-2 whitespace-nowrap">{STATUS[r.status] || r.status}</td>
                  <td className="px-3 py-2">{r.result_note || "—"}</td>
                  <td className="px-3 py-2">{r.recorded_by || "—"}</td>
                </tr>
              ))}
            </Table>
          )}
        </section>
      </div>
    </Layout>
  );
}

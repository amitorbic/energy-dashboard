import { useCallback, useEffect, useRef, useState } from "react";
import EnrollmentLayout from "../../components/EnrollmentLayout";
import api from "../../utils/api";

interface Check { check: string; group: string; label: string; count: number }
interface Mismatch {
  ref: string;
  fingerprint: string;
  check: string;
  what: string;
  expected: string;
  found: string;
  esi_id: string | null;
  customer_id: string | null;
  company_name: string | null;
  confirmation_sid: number | null;
  contract_serial: number | null;
  outside?: boolean;
  reviewed: { note: string; done_by: string; done_at: string } | null;
}
interface Result {
  checks: Check[];
  rows: Mismatch[];
  total: number;
  all: number;
  reviewed: number;
  contracts_without_enrollment: number;
}

const field = { background: "var(--ct-surface)", color: "var(--ct-text-primary)", borderColor: "var(--ct-border-default)" };
const fieldCls = "rounded-[var(--r-sm)] px-2 py-1.5 text-sm border focus:outline-none focus:border-[var(--accent-light)]";
const btn = "px-3 py-1.5 text-sm font-medium whitespace-nowrap rounded-[var(--r-md)] disabled:opacity-50 transition-colors";
const primary = { background: "var(--accent-light)", color: "var(--accent-light-on-solid)" };
const secondary = { border: "1px solid var(--ct-border-default)", color: "var(--ct-text-primary)" };

function message(e: any, fallback: string): string {
  const d = e?.response?.data?.detail;
  return typeof d === "string" ? d : fallback;
}

function Row({ r, label, onDone }: { r: Mismatch; label: string; onDone: (error?: string) => void }) {
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);

  async function send() {
    setBusy(true);
    try {
      if (r.reviewed) await api.post("/enrollment/audit/undo-review", { ref: r.ref });
      else await api.post("/enrollment/audit/review", { ref: r.ref, fingerprint: r.fingerprint, note });
      onDone();
    } catch (e: any) {
      onDone(message(e, "Could not save"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <tr className="border-b align-top" style={{ borderColor: "var(--ct-border-subtle)" }}>
      <td className="px-3 py-2">
        <div style={{ color: "var(--ct-text-primary)" }}>{r.company_name || "—"}</div>
        <div className="font-mono whitespace-nowrap">{r.esi_id || "No ESI ID"}</div>
        <div style={{ color: "var(--ct-text-muted)" }}>
          {[r.outside && "Outside system", r.customer_id && `Customer ${r.customer_id}`, r.confirmation_sid && `Confirmation ${r.confirmation_sid}`,
            r.contract_serial && `Contract ${r.contract_serial}`].filter(Boolean).join(" · ")}
        </div>
      </td>
      <td className="px-3 py-2">
        <div style={{ color: "var(--ct-text-primary)" }}>{r.what}</div>
        <div style={{ color: "var(--ct-text-muted)" }}>{label}</div>
      </td>
      <td className="px-3 py-2">{r.expected}</td>
      <td className="px-3 py-2" style={{ color: "var(--danger-light)" }}>{r.found}</td>
      <td className="px-3 py-2">
        {r.reviewed ? (
          <div className="flex gap-3 items-start justify-between">
            <div>
              <div>{r.reviewed.note}</div>
              <div style={{ color: "var(--ct-text-muted)" }}>{r.reviewed.done_by}, {r.reviewed.done_at.slice(0, 10)}</div>
            </div>
            <button onClick={send} disabled={busy} className={btn} style={secondary}>Undo</button>
          </div>
        ) : (
          <form onSubmit={(e) => { e.preventDefault(); send(); }} className="flex flex-wrap gap-2 w-32 xl:w-auto">
            <input aria-label="Why this difference is fine" placeholder="Why it is fine" value={note} maxLength={500}
              onChange={(e) => setNote(e.target.value)} className={`${fieldCls} w-32 xl:w-48`} style={field} />
            <button type="submit" disabled={busy || !note.trim()} className={btn} style={secondary}>Reviewed</button>
          </form>
        )}
      </td>
    </tr>
  );
}

export default function MismatchesPage() {
  const [data, setData] = useState<Result | null>(null);
  const [check, setCheck] = useState("");
  const [reviewed, setReviewed] = useState(false);
  const [text, setText] = useState("");
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const latest = useRef(0);

  const load = useCallback(async () => {
    const mine = ++latest.current;
    setLoading(true);
    try {
      const r = await api.get("/enrollment/audit/mismatches", {
        params: { check: check || undefined, search: search || undefined, reviewed },
      });
      if (mine === latest.current) setData(r.data);
    } catch (e: any) {
      if (mine === latest.current) setError(message(e, "Could not load the mismatches"));
    } finally {
      if (mine === latest.current) setLoading(false);
    }
  }, [check, search, reviewed]);

  useEffect(() => { load(); }, [load]);

  async function saved(problem?: string) {
    setError(problem || null);
    await load();
  }

  const labels = Object.fromEntries((data?.checks || []).map((c) => [c.check, c.label]));
  const groups = Array.from(new Set((data?.checks || []).map((c) => c.group)));
  const sum = (data?.checks || []).reduce((n, c) => n + c.count, 0);

  return (
    <EnrollmentLayout title="Mismatches">
      <div className="space-y-4">
        <div>
          <h2 className="text-base font-semibold" style={{ color: "var(--ct-text-primary)" }}>Mismatches</h2>
          <p className="text-xs" style={{ color: "var(--ct-text-muted)" }}>
            Compares the confirmation, enrollment, ERCOT response, contract and first bill. Only differences are listed.
          </p>
        </div>

        <div className="flex flex-wrap gap-2 items-center">
          <button onClick={() => { setReviewed(false); setCheck(""); }} aria-pressed={!reviewed} className={btn} style={reviewed ? secondary : primary}>
            Open{data ? ` (${data.all})` : ""}
          </button>
          <button onClick={() => { setReviewed(true); setCheck(""); }} aria-pressed={reviewed} className={btn} style={reviewed ? primary : secondary}>
            Reviewed{data ? ` (${data.reviewed})` : ""}
          </button>
          <select aria-label="Check" value={check} onChange={(e) => setCheck(e.target.value)} className={fieldCls} style={field}>
            <option value="">All checks ({sum})</option>
            {groups.map((g) => (
              <optgroup key={g} label={g}>
                {data!.checks.filter((c) => c.group === g).map((c) => (
                  <option key={c.check} value={c.check}>{c.label} ({c.count})</option>
                ))}
              </optgroup>
            ))}
          </select>
          <form onSubmit={(e) => { e.preventDefault(); setSearch(text.trim()); }} className="flex gap-2">
            <input aria-label="Search" placeholder="ESI ID, customer or confirmation" value={text}
              onChange={(e) => setText(e.target.value)} className={`${fieldCls} w-64`} style={field} />
            <button type="submit" className={btn} style={secondary}>Search</button>
          </form>
        </div>

        {error && <div role="alert" className="text-sm px-4 py-2 rounded-[var(--r-md)]" style={{ background: "var(--danger-light-tint)", color: "var(--danger-light)" }}>{error}</div>}

        {data && data.contracts_without_enrollment > 0 && (
          <p className="text-sm" style={{ color: "var(--ct-text-secondary)" }}>
            {data.contracts_without_enrollment.toLocaleString()} ESI IDs have contracts but no enrollment, so they are not compared. Load them from Existing Customers.
          </p>
        )}

        {!data ? (
          loading && <p className="text-sm" style={{ color: "var(--ct-text-muted)" }}>Loading…</p>
        ) : data.rows.length === 0 ? (
          <p className="text-sm" style={{ color: "var(--ct-text-muted)" }}>
            {check || search ? "Nothing matches this filter." : reviewed ? "Nothing has been reviewed yet." : "No mismatches."}
          </p>
        ) : (
          <>
            {data.total > data.rows.length && (
              <p className="text-xs" style={{ color: "var(--ct-text-muted)" }}>
                Showing the first {data.rows.length} of {data.total.toLocaleString()}. Choose a check or search to narrow the list.
              </p>
            )}
            <div className="overflow-x-auto rounded-[var(--r-md)] border" style={{ borderColor: "var(--ct-border-default)", opacity: loading ? 0.6 : 1 }}>
              <table className="min-w-full text-xs" style={{ color: "var(--ct-text-secondary)", background: "var(--ct-surface)" }}>
                <thead className="border-b" style={{ background: "var(--ct-surface-hover)", borderColor: "var(--ct-border-default)" }}>
                  <tr>
                    {["Customer", "Difference", "Expected", "Found", reviewed ? "Reviewed" : "Mark reviewed"].map((h) => (
                      <th key={h} className="px-3 py-2 text-left font-medium uppercase tracking-wider whitespace-nowrap" style={{ color: "var(--ct-text-muted)" }}>{h}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {data.rows.map((r) => <Row key={`${r.ref}:${r.fingerprint}`} r={r} label={labels[r.check] || r.check} onDone={saved} />)}
                </tbody>
              </table>
            </div>
          </>
        )}
      </div>
    </EnrollmentLayout>
  );
}

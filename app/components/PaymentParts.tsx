// Shared by the Payments pages (waiting, posted, adjustments, old history).
import { ReactNode, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/router";
import api from "../utils/api";
import { isReasonValid } from "./RevertUnpostDialogs";

export const money = (n: number | null | undefined) =>
  n == null ? "—" : new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(n);

// "2026-12-01" is a calendar day, not a moment: new Date() would show the day before.
export const day = (d: string | null | undefined) => {
  if (!d) return "—";
  const [y, m, dd] = d.slice(0, 10).split("-");
  return `${m}/${dd}/${y}`;
};

export function errorText(err: unknown): string {
  const e = err as { response?: { status?: number; data?: { detail?: unknown } }; message?: string };
  const detail = e?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return detail.map((d) => d?.msg ?? "").filter(Boolean).join("; ");
  return e?.message || "Something went wrong";
}

export const inputClass =
  "rounded-[var(--r-sm)] border px-3 py-1.5 text-sm outline-none focus:border-[var(--accent-light)]";
export const inputStyle = {
  borderColor: "var(--ct-border-default)", color: "var(--ct-text-primary)", background: "var(--ct-surface)",
};
export const plainButton =
  "px-3 py-1.5 text-sm rounded-[var(--r-sm)] border transition-colors disabled:opacity-40 hover:bg-[var(--ct-surface-hover)]";
export const plainButtonStyle = { borderColor: "var(--ct-border-default)", color: "var(--ct-text-secondary)" };
export const mainButton = "px-4 py-1.5 text-sm rounded-[var(--r-sm)] font-medium transition-colors disabled:opacity-40";
export const mainButtonStyle = { background: "var(--accent-light)", color: "var(--accent-light-on-solid)" };

export function AgentTabs() {
  const { pathname } = useRouter();
  return (
    <div className="flex gap-4 mb-4 text-sm">
      {[["/payments/agent", "Today"], ["/payments/agent/returned", "Returned payments"], ["/payments/agent/rules", "Rules"]].map(([href, label]) => (
        <Link key={href} href={href} className="hover:underline" aria-current={pathname === href ? "page" : undefined}
          style={pathname === href ? { color: "var(--accent-light)", fontWeight: 500 } : { color: "var(--ct-text-muted)" }}>{label}</Link>
      ))}
    </div>
  );
}

export function PaymentTabs() {
  const { pathname } = useRouter();
  return (
    <div className="flex gap-1 mb-4 border-b" style={{ borderColor: "var(--ct-border-default)" }}>
      {[["/payments/waiting", "Waiting"], ["/payments", "Posted"], ["/payments/adjustments", "Adjustments"], ["/payments/old-history", "Old history"],
        ["/payments/audit", "Audit"], ["/payments/agent", "Agent"]].map(([href, label]) => {
        const on = pathname === href || (href === "/payments/agent" && pathname.startsWith("/payments/agent/"));
        return (
          <Link key={href} href={href} className="px-4 py-2 text-sm font-medium border-b-2 -mb-px"
            style={{ borderColor: on ? "var(--accent-light)" : "transparent",
                     color: on ? "var(--accent-light)" : "var(--ct-text-muted)" }}>
            {label}
          </Link>
        );
      })}
    </div>
  );
}

export interface Home { customer_id: string; esi_id: string; name: string | null; status: string }
export const muted = { color: "var(--ct-text-muted)" };
export const words = (s: string) => s.replace(/_/g, " ").toLowerCase();

export function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <label className="text-xs font-medium block" style={{ color: "var(--ct-text-secondary)" }}>
      {label}
      {children}
    </label>
  );
}
export const wide = `${inputClass} w-full mt-1 font-normal`;

// Finds the customer from a customer ID or ESI ID. Several on one ESI ID: a person chooses.
export function CustomerPicker({ label, start = "", value, onPick }: {
  label: string; start?: string; value: Home | null; onPick: (h: Home | null) => void;
}) {
  const [q, setQ] = useState(start);
  const [homes, setHomes] = useState<Home[] | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!q.trim()) return;
    let old = false;
    const t = setTimeout(() => {
      api.get("/payments/adjustments/homes", { params: { q: q.trim() } }).then(({ data }) => {
        if (old) return;
        setHomes(data.results);
        setError("");
        onPick(data.results.length === 1 ? data.results[0] : null);
      }).catch((e) => { if (!old) setError(errorText(e)); });
    }, 300);
    return () => { old = true; clearTimeout(t); };
  }, [q, onPick]);

  return (
    <div>
      <Field label={label}>
        <input value={q} onChange={(e) => { setQ(e.target.value); setHomes(null); onPick(null); }}
          placeholder="Customer ID or ESI ID" className={wide} style={inputStyle} />
      </Field>
      {homes && homes.length > 1 && (
        <select value={value?.customer_id ?? ""} aria-label={`Choose the customer: ${label}`}
          onChange={(e) => onPick(homes.find((h) => h.customer_id === e.target.value) ?? null)}
          className={`${wide} text-sm`} style={inputStyle}>
          <option value="" disabled>More than one customer: choose</option>
          {homes.map((h) => (
            <option key={`${h.customer_id} ${h.esi_id}`} value={h.customer_id}>{h.customer_id}, {h.name || "no name"} ({words(h.status)})</option>
          ))}
        </select>
      )}
      {error ? <p role="alert" className="text-xs mt-1" style={{ color: "var(--danger-light)" }}>{error}</p>
        : homes?.length === 0 ? <p className="text-xs mt-1" style={{ color: "var(--danger-light)" }}>No customer found</p>
        : value && (
          <p className="text-xs mt-1" style={muted}>
            {value.customer_id}, {value.name || "no name"} ({words(value.status)}), ESI ID {value.esi_id}
          </p>
        )}
    </div>
  );
}

export function Notice({ kind, children }: { kind: "good" | "bad"; children: ReactNode }) {
  const c = kind === "good" ? "success" : "danger";
  return (
    <div role={kind === "bad" ? "alert" : "status"} className="mb-4 rounded-[var(--r-lg)] px-4 py-3 text-sm"
      style={{ background: `var(--${c}-light-tint)`, color: `var(--${c}-light)` }}>
      {children}
    </div>
  );
}

export function Dialog({ title, wide, children }: { title: string; wide?: boolean; children: ReactNode }) {
  return (
    <div className="fixed inset-0 bg-black/50 flex items-center justify-center z-50 p-4">
      <div role="dialog" aria-label={title}
        className={`rounded-[var(--r-lg)] shadow-xl w-full ${wide ? "max-w-2xl" : "max-w-md"} max-h-[85vh] overflow-y-auto p-6 space-y-4`}
        style={{ background: "var(--ct-surface)" }}>
        <h3 className="text-base font-semibold" style={{ color: "var(--ct-text-primary)" }}>{title}</h3>
        {children}
      </div>
    </div>
  );
}

// Asks for a real reason, then runs the action. A refusal is shown here, and
// `instead` can offer the other way to do it.
export function ReasonDialog({ title, about, effect, button, onRun, onClose, instead }: {
  title: string; about: ReactNode; effect: string; button: string;
  onRun: (reason: string) => Promise<void>; onClose: () => void;
  instead?: (error: string) => { button: string; effect: string; run: (reason: string) => Promise<void> } | null;
}) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const other = error && instead ? instead(error) : null;

  const go = async (run: (reason: string) => Promise<void>) => {
    setBusy(true);
    try {
      await run(reason.trim());
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog title={title}>
      <div className="text-sm space-y-1 rounded-[var(--r-md)] p-3"
        style={{ color: "var(--ct-text-secondary)", background: "var(--ct-surface-hover)" }}>
        {about}
        <p className="text-xs mt-2">{other ? other.effect : effect}</p>
      </div>
      <label className="text-xs font-medium block" style={{ color: "var(--ct-text-secondary)" }}>
        Reason (at least 10 characters)
        <textarea value={reason} onChange={(e) => setReason(e.target.value)} rows={2} maxLength={500}
          className={`${inputClass} w-full mt-1 font-normal`} style={inputStyle} />
      </label>
      {error && <p role="alert" className="text-sm" style={{ color: "var(--danger-light)" }}>{error}</p>}
      <div className="flex gap-2 justify-end">
        <button onClick={onClose} disabled={busy} className={plainButton} style={plainButtonStyle}>Cancel</button>
        <button onClick={() => go(other ? other.run : onRun)} disabled={busy || !isReasonValid(reason)}
          className={mainButton} style={{ background: "var(--danger-light)", color: "#ffffff" }}>
          {busy ? "Working..." : other ? other.button : button}
        </button>
      </div>
    </Dialog>
  );
}

interface HistoryRow {
  id: number; action: string; actor: string; reason: string | null; created_at: string;
  before_json: string | null; after_json: string | null;
}

// "100.00" and "100" are the same amount.
const same = (k: string, a: unknown, b: unknown) =>
  String(a ?? "") === String(b ?? "") || (k.endsWith("amount") && a != null && b != null && Number(a) === Number(b));

const FIELDS: Record<string, string> = {
  customer_id: "Customer ID", account_number: "Customer ID", esi_id: "ESI ID", amount: "Amount",
  payment_date: "Payment date", received_date: "Received date", method: "Method",
  reference_number: "Reference", customer_name: "Name", notes: "Notes", status: "Status",
  tax_amount: "Tax", reference: "Type", entry_date: "Date", posted_date: "Posted date",
};

function changes(h: HistoryRow): string[] {
  try {
    const a = JSON.parse(h.before_json || "null"), b = JSON.parse(h.after_json || "null");
    if (!a || !b) return [];
    return Object.keys(FIELDS)
      .filter((k) => k in a && k in b && !same(k, a[k], b[k]))
      .map((k) => `${FIELDS[k]}: ${a[k] ?? "empty"} → ${b[k] ?? "empty"}`);
  } catch {
    return [];
  }
}

export function HistoryDialog({ query, onClose, title = "Payment history" }: { query: string; onClose: () => void; title?: string }) {
  const [rows, setRows] = useState<HistoryRow[] | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    api.get(`/payments/history?${query}`)
      .then((r) => setRows(r.data.results))
      .catch((e) => setError(errorText(e)));
  }, [query]);

  return (
    <Dialog title={title} wide>
      {error && <p role="alert" className="text-sm" style={{ color: "var(--danger-light)" }}>{error}</p>}
      {!rows && !error && <p className="text-sm" style={{ color: "var(--ct-text-muted)" }}>Loading...</p>}
      {rows?.length === 0 && (
        <p className="text-sm" style={{ color: "var(--ct-text-muted)" }}>Nothing recorded here.</p>
      )}
      {rows?.map((h) => (
        <div key={h.id} className="text-sm border-b pb-2 last:border-0" style={{ borderColor: "var(--ct-border-subtle)" }}>
          <p style={{ color: "var(--ct-text-primary)" }}>
            <span className="font-medium">{h.action.replace(/_/g, " ")}</span> by {h.actor}
            <span className="ml-2 text-xs" style={{ color: "var(--ct-text-muted)" }}>
              {day(h.created_at)} {h.created_at.slice(11, 16)}
            </span>
          </p>
          {h.reason && <p style={{ color: "var(--ct-text-secondary)" }}>{h.reason}</p>}
          {changes(h).map((c) => <p key={c} className="text-xs" style={{ color: "var(--ct-text-muted)" }}>{c}</p>)}
        </div>
      ))}
      <div className="flex justify-end">
        <button onClick={onClose} className={plainButton} style={plainButtonStyle}>Close</button>
      </div>
    </Dialog>
  );
}

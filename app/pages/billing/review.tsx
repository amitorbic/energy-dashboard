import { useCallback, useEffect, useState } from "react";
import BillingEngineLayout from "../../components/BillingEngineLayout";
import Link from "next/link";
import api from "../../utils/api";
import { isAdmin } from "../../utils/auth";

// ── types ─────────────────────────────────────────────────────────────────────

interface UnmatchedEsi {
  id: number;
  esi_id: string;
  service_start: string;
  service_end: string;
  usage_kwh: number | null;
  tdsp_name: string | null;
  created_at: string;
  original_filename: string | null;
  file_date: string | null;
}

interface UnknownCharge {
  id: number;
  esi_id: string;
  charge_code: string;
  charge_description: string | null;
  charge_amount: number;
  tdsp_name: string | null;
  service_start: string;
  service_end: string;
  created_at: string;
  original_filename: string | null;
}

interface ReadyPeriod {
  id: number;
  esi_id: string;
  service_start: string;
  service_end: string;
  billing_days: number;
  usage_kwh: number | null;
  has_810: number;
  status: string;
  created_at: string;
  received: string;
  exceptions: string[];
}

interface ReadyData {
  rows: ReadyPeriod[];
  total: number;
  all: number;
  counts: Record<string, number>;
  cant_generate: string[];
  open: string[];
  date_from: string;
  date_to: string;
}

interface No867 {
  esi_id: string;
  document_tracking_number: string | null;
  service_start: string | null;
  service_end: string | null;
  charge_total: number | null;
  tdsp_name: string | null;
  received: string;
}

interface NoTransactions {
  esi_id: string;
  home_status: string;
  last_867: string | null;
  days_since: number | null;
}

interface GeneratedBill {
  id: number;
  invoice_number: string;
  billing_period_id: number;
  esi_id: string;
  service_start: string;
  service_end: string;
  received: string;
  usage_kwh: number | null;
  total_amount: number;
  amount_due: number;
  due_date: string;
  exceptions: string[];
  holds: string[];
}

interface GeneratedData {
  rows: GeneratedBill[];
  total: number;
  all: number;
  counts: Record<string, number>;
  checks: { key: string; number: number; label: string }[];
  holds: string[];
  revert_only: string[];
  open: Record<string, string>;
}

type BucketKey = "ready" | "generated" | "unknown";
type UnknownKey = "unmatched" | "charges" | "no867" | "quiet";

// ── helpers ───────────────────────────────────────────────────────────────────

function fmt(v: number | null | undefined, decimals = 4): string {
  if (v == null) return "—";
  return Number(v).toFixed(decimals);
}

function period(start: string, end: string) {
  return `${start} – ${end}`;
}

function Spinner() {
  return (
    <svg className="w-4 h-4 animate-spin" style={{ color: "var(--ct-text-muted)" }} viewBox="0 0 24 24" fill="none">
      <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
      <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
    </svg>
  );
}

function EmptyRow({ cols, msg }: { cols: number; msg: string }) {
  return (
    <tr>
      <td colSpan={cols} className="px-4 py-8 text-center text-sm" style={{ color: "var(--ct-text-muted)" }}>
        {msg}
      </td>
    </tr>
  );
}

// ── tab badge ─────────────────────────────────────────────────────────────────

function Badge({ count, loading }: { count: number; loading: boolean }) {
  if (loading) return <span className="ml-1.5 text-xs" style={{ color: "var(--ct-text-muted)" }}>…</span>;
  if (count === 0) return null;
  return (
    <span
      className="ml-1.5 inline-flex items-center justify-center px-1.5 py-0.5 rounded-full text-xs font-semibold min-w-[1.25rem]"
      style={{ background: "var(--accent-light-tint)", color: "var(--accent-light)" }}
    >
      {count}
    </span>
  );
}

// ── tables ────────────────────────────────────────────────────────────────────

function UnmatchedTable({ rows, loading, onRefresh }: {
  rows: UnmatchedEsi[];
  loading: boolean;
  onRefresh: () => void;
}) {
  const [deletingId, setDeletingId] = useState<number | null>(null);
  const [rowError, setRowError]     = useState<{ id: number; msg: string } | null>(null);
  // Read after mount: the server render has no localStorage, so reading the
  // role during render made the two renders differ (hydration error).
  const [admin, setAdmin] = useState(false);
  useEffect(() => { setAdmin(isAdmin()); }, []);

  const handleDelete = async (row: UnmatchedEsi) => {
    if (!window.confirm(
      `Delete unmatched record for ESI ${row.esi_id} (${period(row.service_start, row.service_end)})?\n\n` +
      `This permanently removes this record. Blocked if it has already been matched to a billing period.`
    )) return;

    setRowError(null);
    setDeletingId(row.id);
    try {
      await api.delete(`/admin/edi-867-usage/${row.id}`);
      onRefresh();
    } catch (e: any) {
      setRowError({ id: row.id, msg: e?.response?.data?.detail ?? "Delete failed." });
    } finally {
      setDeletingId(null);
    }
  };

  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs">
        <thead className="border-b" style={{ background: "var(--ct-surface-hover)", borderColor: "var(--ct-border-subtle)" }}>
          <tr>
            <th className="px-3 py-2.5 text-left font-medium" style={{ color: "var(--ct-text-muted)" }}>ESI ID</th>
            <th className="px-3 py-2.5 text-left font-medium" style={{ color: "var(--ct-text-muted)" }}>Service Period</th>
            <th className="px-3 py-2.5 text-right font-medium" style={{ color: "var(--ct-text-muted)" }}>Usage (kWh)</th>
            <th className="px-3 py-2.5 text-left font-medium" style={{ color: "var(--ct-text-muted)" }}>TDSP</th>
            <th className="px-3 py-2.5 text-left font-medium" style={{ color: "var(--ct-text-muted)" }}>Source File</th>
            <th className="px-3 py-2.5 text-left font-medium whitespace-nowrap" style={{ color: "var(--ct-text-muted)" }}>Loaded At</th>
            {admin && <th className="px-3 py-2.5 text-right font-medium" style={{ color: "var(--ct-text-muted)" }}>&nbsp;</th>}
          </tr>
        </thead>
        <tbody className="divide-y" style={{ borderColor: "var(--ct-border-subtle)" }}>
          {loading ? (
            <EmptyRow cols={admin ? 7 : 6} msg="Loading…" />
          ) : rows.length === 0 ? (
            <EmptyRow cols={admin ? 7 : 6} msg="No unmatched ESI IDs." />
          ) : (
            rows.map((r) => (
              <tr key={r.id} className="transition-colors hover:bg-[var(--ct-surface-hover)]">
                <td className="px-3 py-2 font-mono" style={{ color: "var(--ct-text-primary)" }}>{r.esi_id}</td>
                <td className="px-3 py-2 whitespace-nowrap" style={{ color: "var(--ct-text-secondary)" }}>
                  {period(r.service_start, r.service_end)}
                </td>
                <td className="px-3 py-2 text-right" style={{ color: "var(--ct-text-secondary)" }}>
                  {fmt(r.usage_kwh, 2)}
                </td>
                <td className="px-3 py-2" style={{ color: "var(--ct-text-secondary)" }}>{r.tdsp_name ?? "—"}</td>
                <td className="px-3 py-2 max-w-xs truncate" style={{ color: "var(--ct-text-muted)" }} title={r.original_filename ?? ""}>
                  {r.original_filename ?? "—"}
                </td>
                <td className="px-3 py-2 whitespace-nowrap" style={{ color: "var(--ct-text-muted)" }}>
                  {r.created_at ? new Date(r.created_at).toLocaleString() : "—"}
                </td>
                {admin && (
                  <td className="px-3 py-2 text-right">
                    <button
                      onClick={() => handleDelete(r)}
                      disabled={deletingId === r.id}
                      className="text-xs disabled:opacity-40 transition-colors hover:text-[var(--danger-light)]"
                      style={{ color: "var(--danger-light)" }}
                      title="Delete this record (blocked if already matched to a billing period)"
                    >
                      {deletingId === r.id ? "…" : "Delete"}
                    </button>
                    {rowError?.id === r.id && (
                      <p className="text-xs mt-1 max-w-[220px] ml-auto text-right" style={{ color: "var(--danger-light)" }}>{rowError.msg}</p>
                    )}
                  </td>
                )}
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  );
}

function UnknownChargesTable({ rows, loading }: { rows: UnknownCharge[]; loading: boolean }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs">
        <thead className="border-b" style={{ background: "var(--ct-surface-hover)", borderColor: "var(--ct-border-subtle)" }}>
          <tr>
            <th className="px-3 py-2.5 text-left font-medium" style={{ color: "var(--ct-text-muted)" }}>Charge Code</th>
            <th className="px-3 py-2.5 text-left font-medium" style={{ color: "var(--ct-text-muted)" }}>Description</th>
            <th className="px-3 py-2.5 text-left font-medium" style={{ color: "var(--ct-text-muted)" }}>ESI ID</th>
            <th className="px-3 py-2.5 text-right font-medium" style={{ color: "var(--ct-text-muted)" }}>Amount ($)</th>
            <th className="px-3 py-2.5 text-left font-medium" style={{ color: "var(--ct-text-muted)" }}>Service Period</th>
            <th className="px-3 py-2.5 text-left font-medium" style={{ color: "var(--ct-text-muted)" }}>TDSP</th>
            <th className="px-3 py-2.5 text-left font-medium" style={{ color: "var(--ct-text-muted)" }}>Source File</th>
          </tr>
        </thead>
        <tbody className="divide-y" style={{ borderColor: "var(--ct-border-subtle)" }}>
          {loading ? (
            <EmptyRow cols={7} msg="Loading…" />
          ) : rows.length === 0 ? (
            <EmptyRow cols={7} msg="No unknown charge codes." />
          ) : (
            rows.map((r) => (
              <tr key={r.id} className="transition-colors hover:bg-[var(--ct-surface-hover)]">
                <td className="px-3 py-2">
                  <span
                    className="font-mono font-medium px-1.5 py-0.5 rounded-[var(--r-sm)]"
                    style={{ background: "var(--amber-light-tint)", color: "var(--amber-light)" }}
                  >
                    {r.charge_code}
                  </span>
                </td>
                <td className="px-3 py-2" style={{ color: "var(--ct-text-secondary)" }}>{r.charge_description ?? "—"}</td>
                <td className="px-3 py-2 font-mono" style={{ color: "var(--ct-text-primary)" }}>{r.esi_id}</td>
                <td className="px-3 py-2 text-right" style={{ color: "var(--ct-text-secondary)" }}>
                  {Number(r.charge_amount).toFixed(2)}
                </td>
                <td className="px-3 py-2 whitespace-nowrap" style={{ color: "var(--ct-text-secondary)" }}>
                  {period(r.service_start, r.service_end)}
                </td>
                <td className="px-3 py-2" style={{ color: "var(--ct-text-secondary)" }}>{r.tdsp_name ?? "—"}</td>
                <td className="px-3 py-2 max-w-xs truncate" style={{ color: "var(--ct-text-muted)" }} title={r.original_filename ?? ""}>
                  {r.original_filename ?? "—"}
                </td>
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  );
}

function No867Table({ rows, total, loading }: { rows: No867[]; total: number; loading: boolean }) {
  return (
    <div className="overflow-x-auto">
      <p className="px-3 py-2 text-xs border-b" style={{ borderColor: "var(--ct-border-subtle)", color: "var(--ct-text-muted)" }}>
        Utility invoices (810) received in the dates above with no usage (867) to bill them with.
        {total > rows.length && ` Showing ${rows.length} of ${total}.`}
      </p>
      <table className="w-full text-xs">
        <thead className="border-b" style={{ background: "var(--ct-surface-hover)", borderColor: "var(--ct-border-subtle)" }}>
          <tr>
            {["ESI ID", "Service Period", "810 Received", "Charges ($)", "TDSP", "Tracking No."].map((h) => (
              <th key={h} className={`px-3 py-2.5 font-medium ${h === "Charges ($)" ? "text-right" : "text-left"}`}
                style={{ color: "var(--ct-text-muted)" }}>{h}</th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y" style={{ borderColor: "var(--ct-border-subtle)" }}>
          {loading ? <EmptyRow cols={6} msg="Loading…" /> : rows.length === 0 ? <EmptyRow cols={6} msg="No 810s waiting for an 867." /> :
            rows.map((r, k) => (
              <tr key={k} className="transition-colors hover:bg-[var(--ct-surface-hover)]">
                <td className="px-3 py-2 font-mono" style={{ color: "var(--ct-text-primary)" }}>{r.esi_id}</td>
                <td className="px-3 py-2 whitespace-nowrap" style={{ color: "var(--ct-text-secondary)" }}>
                  {r.service_start ? period(r.service_start, r.service_end ?? "") : "—"}
                </td>
                <td className="px-3 py-2 whitespace-nowrap" style={{ color: "var(--ct-text-secondary)" }}>{r.received}</td>
                <td className="px-3 py-2 text-right" style={{ color: "var(--ct-text-secondary)" }}>{fmt(r.charge_total, 2)}</td>
                <td className="px-3 py-2" style={{ color: "var(--ct-text-secondary)" }}>{r.tdsp_name ?? "—"}</td>
                <td className="px-3 py-2 font-mono" style={{ color: "var(--ct-text-muted)" }}>{r.document_tracking_number ?? "—"}</td>
              </tr>
            ))}
        </tbody>
      </table>
    </div>
  );
}

const QUIET_DAYS = [15, 30, 50, 90];

function QuietTable({ rows, total, days, onDays, loading }: {
  rows: NoTransactions[]; total: number; days: number; onDays: (d: number) => void; loading: boolean;
}) {
  return (
    <div className="overflow-x-auto">
      <div className="px-3 py-2 flex flex-wrap items-center gap-2 text-xs border-b" style={{ borderColor: "var(--ct-border-subtle)", color: "var(--ct-text-muted)" }}>
        <span>Active ESI IDs with no usage (867) received for more than</span>
        {QUIET_DAYS.map((d) => (
          <Chip key={d} active={days === d} label={`${d} days`} count={days === d ? total : 0}
            hideCount={days !== d} onClick={() => onDays(d)} />
        ))}
        {total > rows.length && <span>Showing {rows.length} of {total}.</span>}
      </div>
      <table className="w-full text-xs">
        <thead className="border-b" style={{ background: "var(--ct-surface-hover)", borderColor: "var(--ct-border-subtle)" }}>
          <tr>
            {["ESI ID", "Home", "Last 867 Received", "Days Since"].map((h) => (
              <th key={h} className={`px-3 py-2.5 font-medium ${h === "Days Since" ? "text-right" : "text-left"}`}
                style={{ color: "var(--ct-text-muted)" }}>{h}</th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y" style={{ borderColor: "var(--ct-border-subtle)" }}>
          {loading ? <EmptyRow cols={4} msg="Loading…" /> : rows.length === 0 ? <EmptyRow cols={4} msg="None." /> :
            rows.map((r) => (
              <tr key={r.esi_id} className="transition-colors hover:bg-[var(--ct-surface-hover)]">
                <td className="px-3 py-2 font-mono" style={{ color: "var(--ct-text-primary)" }}>{r.esi_id}</td>
                <td className="px-3 py-2" style={{ color: "var(--ct-text-secondary)" }}>{r.home_status.replace(/_/g, " ")}</td>
                <td className="px-3 py-2 whitespace-nowrap" style={{ color: "var(--ct-text-secondary)" }}>{r.last_867 ?? "Never"}</td>
                <td className="px-3 py-2 text-right" style={{ color: "var(--ct-text-secondary)" }}>{r.days_since ?? "—"}</td>
              </tr>
            ))}
        </tbody>
      </table>
    </div>
  );
}

// Enrollment issues shown on Ready to Bill (user, 2026-12-23).
// Exceptions a period can carry (billing_periods.flags), in words. Wording
// from the engine's own notes (controllers/billing_engine.py, bill_exceptions.py).
const EXCEPTIONS: Record<string, string> = {
  waiting_for_810:
    "The usage (867) is in but the utility's invoice (810) isn't yet, so there are no TDSP charges. Can't be generated until the 810 arrives",
  first_bill: "No bill yet for this ESI ID and its customer ID",
  final_bill: "The 867 is marked ORIGINAL_FINAL, or the ESI ID's home is going final",
  prior_usage_not_billed:
    "This ESI ID has an earlier period that isn't billed yet. This one can still be billed first",
  contract_coverage_gap:
    "Some days of the period have no contract, not even the default one, so the period has no charges. Can't be generated: fix the contracts in enrollment, then revert",
  expired_contract:
    "Flag from an older billing run; billing no longer sets it. Can't be generated: revert to bill it again with today's contract rules",
  contracts_cover_same_days:
    "Two or more active contracts cover the same days, so the energy charge counts those days once per contract. The bill is held at posting: fix the contracts, then revert",
  multi_contract_period:
    "More than one contract covers the period; the energy charge is split between them by days",
  bundled_contract:
    "Every contract of the period is bundled: the TDSP's charges are in the contract rate and are not billed again",
  bundled_and_non_bundled_contracts:
    "A bundled and a non-bundled contract: the TDSP's charges are billed in full and the bill is held at posting for a decision",
  addon_rate_missing: "An add-on of the contract has no rate",
  usage_variation_over_20pct: "Usage differs by more than 20% from the previous period's",
  usage_and_rated_usage_differ: "The usage in the 810 is not the same as the usage in the 867",
  not_rated: "The 810 is in but has no usage or rates",
  missing_idr_usage_rates: "A charge line of the 810 has a quantity but no rate",
  duplicate_transactions: "The 810 for this ESI ID and period was received more than once (a resent 867 is dropped at upload)",
  zero_usage: "The 867's usage is 0",
  next_service_already_billed: "A later period of this ESI ID is already billed (a flag for now)",
  no_contract_available: "The ESI ID has no active contract at all",
  contract_starts_after_service_start: "The contract starts after the period starts",
  contract_ends_before_service_end: "The contract ends before the period ends",
  new_contract_starts: "A new contract starts inside the period",
  default_contract_used: "Some days have no contract and are billed on the default contract",
  inactive_account: "The ESI ID has no active or going-final home",
  customer_not_yet_active: "The ESI ID's home is still pending or submitted",
  final_867_home_not_going_final: "The 867 is ORIGINAL_FINAL but the home is not set to going final",
  going_final_with_regular_867: "The home is going final but the 867 is a regular ORIGINAL",
  missing_load_profile_or_zone: "The home's load profile is blank, or its zone (the second part, e.g. NCENT) isn't a known one",
  going_final_home_has_no_end_date: "The ESI ID has a going-final and an active home, and the going-final home has no service end saved, so it is taken as still running",
  missing_mcpe_rates: "MCPE (LMP) contract, and its zone has no real-time and day-ahead prices for the period",
  missing_partial_mcpe_rates: "MCPE (LMP) contract, and its zone has real-time and day-ahead prices for only some days of the period",
  service_start_not_customer_start: "First bill: the period's start isn't the home's service start",
  service_end_not_customer_end: "Final bill: the period's end isn't the home's service end",
};
const LABELS: Record<string, string> = {
  waiting_for_810: "Waiting for 810",
  first_bill: "First bill",
  final_bill: "Final bill",
  prior_usage_not_billed: "Previous usage not billed",
  multi_contract_period: "More than one contract",
  usage_variation_over_20pct: "> 20% variation in usage",
  usage_and_rated_usage_differ: "Usage and rated usage different",
  not_rated: "Not rated",
  missing_idr_usage_rates: "Missing IDR usage rates",
  duplicate_transactions: "Duplicate transactions",
  zero_usage: "Zero usage",
  next_service_already_billed: "Next service already billed",
  no_contract_available: "No contract available",
  contract_starts_after_service_start: "Contract starts after service start",
  contract_ends_before_service_end: "Contract ends before service end",
  new_contract_starts: "New contract starts",
  default_contract_used: "Default contract used",
  inactive_account: "Inactive account",
  customer_not_yet_active: "Customer not yet active",
  final_867_home_not_going_final: "Final 867, home not going final",
  going_final_with_regular_867: "Going final with regular 867",
  missing_load_profile_or_zone: "Missing load profile or zone",
  service_start_not_customer_start: "Start not customer start",
  service_end_not_customer_end: "End not customer end",
  previous_service_usage_will_be_billed: "Previous service usage will be billed",
  previous_autopay_not_drafted: "Previous ACH/card not drafted",
  usage_not_processed: "Usage not processed",
  service_cycle_id_mismatch: "Service cycle ID mismatch",
  missing_settlement_charges: "Missing settlement charges",
  going_final_home_has_no_end_date: "Going final, no end date",
  missing_mcpe_rates: "Missing MCPE rates",
  missing_partial_mcpe_rates: "Missing partial MCPE rates",
  master_sub_setup_mismatch: "Master/sub setup mismatch",
  master_sub_not_same_date: "Master and sub not same date",
  interval_usage_not_loaded: "Interval usage not loaded",
  previous_t0_charges_will_be_billed: "Previous T0 charges will be billed",
};
// Filter order after the can't-generate ones; anything else follows by count.
const ORDER = ["first_bill", "final_bill", "prior_usage_not_billed", "multi_contract_period"];
const NONE = "none";
const ALL = "";

const words = (f: string) => LABELS[f] ?? f.replace(/_/g, " ");

interface Outcome {
  verb: string;
  succeeded: number;
  skipped: { id: number; label: string; reason: string }[];
}

function Chip({ active, label, count, warn, title, hideCount, onClick }: {
  active: boolean; label: string; count: number; warn?: boolean; title?: string; hideCount?: boolean; onClick: () => void;
}) {
  return (
    <button
      onClick={onClick}
      title={title}
      className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium border transition-colors"
      style={active
        ? { background: "var(--accent-light)", borderColor: "var(--accent-light)", color: "#fff" }
        : { borderColor: warn ? "#fecaca" : "var(--ct-border-default)", color: warn ? "#b91c1c" : "var(--ct-text-secondary)" }}
    >
      {label}
      {!hideCount && <span className="font-semibold">{count}</span>}
    </button>
  );
}

function ReadyToGenerate({ data, filter, onFilter, loading, onRefresh }: {
  data: ReadyData | null;
  filter: string;
  onFilter: (f: string) => void;
  loading: boolean;
  onRefresh: () => Promise<void>;
}) {
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [busy, setBusy]         = useState(false);
  const [error, setError]       = useState("");
  const [outcome, setOutcome]   = useState<Outcome | null>(null);
  // Revert is admin only on the API; read after mount (see UnmatchedTable).
  const [admin, setAdmin] = useState(false);
  useEffect(() => { setAdmin(isAdmin()); }, []);

  const rows = data?.rows ?? [];
  const counts = data?.counts ?? {};
  const CANT_GENERATE = new Set(data?.cant_generate ?? []);
  // Counts cover every period in the date range (worked out on the server).
  const rank = (f: string) => CANT_GENERATE.has(f) ? -1 : ORDER.includes(f) ? ORDER.indexOf(f) : ORDER.length;
  // Every built exception shows, 0 or not; the open ones are listed apart.
  const open = new Set(data?.open ?? []);
  const flagKeys = [...new Set([...Object.keys(EXCEPTIONS), ...Object.keys(counts)])]
    .filter((f) => f !== NONE && !open.has(f) && (f in counts || f in LABELS))
    .sort((x, y) => rank(x) - rank(y) || (counts[y] ?? 0) - (counts[x] ?? 0));

  // The server sends only the rows of the picked filter; selection is of those.
  const visible = rows;
  const chosen = visible.filter((r) => selected.has(r.id));
  const allSelected = visible.length > 0 && chosen.length === visible.length;
  const blockedChosen = chosen.filter((r) => r.exceptions.some((f) => CANT_GENERATE.has(f))).length;
  const cols = 8;

  const toggle = (id: number) => setSelected((prev) => {
    const next = new Set(prev);
    if (next.has(id)) next.delete(id); else next.add(id);
    return next;
  });
  const toggleAll = () => setSelected((prev) => {
    const next = new Set(prev);
    for (const r of visible) { if (allSelected) next.delete(r.id); else next.add(r.id); }
    return next;
  });
  const pickFilter = (f: string) => { onFilter(f); setSelected(new Set()); setOutcome(null); };

  const run = async (verb: string, url: string, question: string) => {
    if (!window.confirm(question)) return;
    setBusy(true);
    setError("");
    setOutcome(null);
    try {
      const res = await api.post(url, { billing_period_ids: chosen.map((r) => r.id) });
      const labels = new Map(chosen.map((r) => [r.id, `${r.esi_id}, ${period(r.service_start, r.service_end)}`]));
      const results: { id: number; success: boolean; reason?: string }[] = res.data.results;
      setSelected(new Set());
      setOutcome({
        verb,
        succeeded: res.data.succeeded,
        skipped: results.filter((x) => !x.success)
          .map((x) => ({ id: x.id, label: labels.get(x.id) ?? String(x.id), reason: x.reason ?? "" })),
      });
      await onRefresh();
    } catch (e: any) {
      const d = e?.response?.data?.detail;
      setError(typeof d === "string" ? d : `${verb} failed.`);
    } finally {
      setBusy(false);
    }
  };

  const n = chosen.length;
  const plural = n === 1 ? "" : "s";
  const generate = () => run("Generated", "/billing-engine/periods/bulk-generate",
    `Generate ${n} bill${plural}?\n\nEach period is approved and its bill is made.` +
    (blockedChosen ? `\n\n${blockedChosen} of them can't be generated (contract issue or waiting for the 810) and will be skipped.` : ""));
  const revert = () => run("Reverted", "/admin/billing-periods/bulk-revert",
    `Revert ${n} billing period${plural}?\n\nEach one is billed again from its EDI with the contracts as they are now. ` +
    "Fix the contracts in enrollment first, or the exception comes back.");

  return (
    <div className="overflow-x-auto">
      <div className="px-3 py-2.5 flex flex-wrap items-center gap-2 border-b" style={{ borderColor: "var(--ct-border-subtle)" }}>
        <Chip active={filter === ALL} label="All" count={data?.all ?? 0} onClick={() => pickFilter(ALL)} />
        <Chip active={filter === NONE} label="No exceptions" count={counts[NONE] ?? 0} onClick={() => pickFilter(NONE)} />
        {flagKeys.map((f) => (
          <Chip key={f} active={filter === f} label={words(f)} count={counts[f] ?? 0}
            warn={CANT_GENERATE.has(f)} title={EXCEPTIONS[f]} onClick={() => pickFilter(f)} />
        ))}
      </div>
      {open.size > 0 && (
        <div className="px-3 py-2 text-xs border-b" style={{ borderColor: "var(--ct-border-subtle)", color: "var(--ct-text-muted)" }}>
          Not checked yet: {[...open].map(words).join(" · ")}
        </div>
      )}
      <div className="px-3 py-2.5 flex flex-wrap items-center gap-3 text-xs border-b" style={{ borderColor: "var(--ct-border-subtle)", color: "var(--ct-text-muted)" }}>
        <button
          onClick={generate}
          disabled={busy || loading || n === 0}
          className="px-3 py-1.5 rounded-[var(--r-sm)] font-medium disabled:opacity-40"
          style={{ background: "var(--accent-light)", color: "#fff" }}
        >
          {busy ? "Working…" : `Generate selected (${n})`}
        </button>
        {admin && (
          <button
            onClick={revert}
            disabled={busy || loading || n === 0}
            className="px-3 py-1.5 rounded-[var(--r-sm)] font-medium border disabled:opacity-40"
            style={{ borderColor: "var(--ct-border-default)", color: "var(--ct-text-secondary)" }}
          >
            {`Revert selected (${n})`}
          </button>
        )}
        <span>
          {filter !== ALL && filter !== NONE && EXCEPTIONS[filter] ? EXCEPTIONS[filter] + "." :
            "Pick an exception to check those periods. If they're fine, select all and generate; if not, fix the cause and revert."}
          {!admin && " Reverting needs an admin login."}
        </span>
      </div>
      {data && data.total > rows.length && (
        <div className="px-3 py-2 text-xs border-b" style={{ borderColor: "var(--ct-border-subtle)", color: "var(--ct-text-muted)" }}>
          Showing the newest {rows.length} of {data.total} periods. Narrow the dates to see the rest.
        </div>
      )}
      {error && (
        <div className="px-3 py-2 text-xs" style={{ background: "var(--danger-light-tint)", color: "var(--danger-light)" }}>{error}</div>
      )}
      {outcome && (
        <div className="px-3 py-2 text-xs border-b" style={{ borderColor: "var(--ct-border-subtle)", color: "var(--ct-text-secondary)" }}>
          <p>{outcome.succeeded} {outcome.verb.toLowerCase()}, {outcome.skipped.length} skipped.</p>
          {outcome.skipped.length > 0 && (
            <ul className="mt-1 max-h-40 overflow-y-auto" style={{ color: "var(--danger-light)" }}>
              {outcome.skipped.map((s) => <li key={s.id}>{s.label}: {s.reason}</li>)}
            </ul>
          )}
        </div>
      )}
      <table className="w-full text-xs">
        <thead className="border-b" style={{ background: "var(--ct-surface-hover)", borderColor: "var(--ct-border-subtle)" }}>
          <tr>
            <th className="px-3 py-2.5 text-left w-8">
              <input type="checkbox" aria-label="Select all" checked={allSelected}
                disabled={busy || loading || visible.length === 0} onChange={toggleAll} />
            </th>
            <th className="px-3 py-2.5 text-left font-medium" style={{ color: "var(--ct-text-muted)" }}>ESI ID</th>
            <th className="px-3 py-2.5 text-left font-medium" style={{ color: "var(--ct-text-muted)" }}>Service Period</th>
            <th className="px-3 py-2.5 text-left font-medium whitespace-nowrap" style={{ color: "var(--ct-text-muted)" }}>867 Received</th>
            <th className="px-3 py-2.5 text-right font-medium" style={{ color: "var(--ct-text-muted)" }}>Usage (kWh)</th>
            <th className="px-3 py-2.5 text-center font-medium" style={{ color: "var(--ct-text-muted)" }}>810</th>
            <th className="px-3 py-2.5 text-left font-medium" style={{ color: "var(--ct-text-muted)" }}>Status</th>
            <th className="px-3 py-2.5 text-left font-medium" style={{ color: "var(--ct-text-muted)" }}>Exceptions</th>
          </tr>
        </thead>
        <tbody className="divide-y" style={{ borderColor: "var(--ct-border-subtle)" }}>
          {loading ? (
            <EmptyRow cols={cols} msg="Loading…" />
          ) : visible.length === 0 ? (
            <EmptyRow cols={cols} msg="No billing periods here." />
          ) : (
            visible.map((r) => (
              <tr key={r.id} className="transition-colors hover:bg-[var(--ct-surface-hover)]">
                <td className="px-3 py-2">
                  <input type="checkbox" aria-label={`Select ${r.esi_id}, ${period(r.service_start, r.service_end)}`}
                    checked={selected.has(r.id)} disabled={busy || loading} onChange={() => toggle(r.id)} />
                </td>
                <td className="px-3 py-2 font-mono">
                  <Link href={`/billing/periods/${r.id}`} className="hover:underline" style={{ color: "var(--accent-light)" }}>
                    {r.esi_id}
                  </Link>
                </td>
                <td className="px-3 py-2 whitespace-nowrap" style={{ color: "var(--ct-text-secondary)" }}>
                  {period(r.service_start, r.service_end)}
                </td>
                <td className="px-3 py-2 whitespace-nowrap" style={{ color: "var(--ct-text-secondary)" }}>{r.received}</td>
                <td className="px-3 py-2 text-right" style={{ color: "var(--ct-text-secondary)" }}>{fmt(r.usage_kwh, 2)}</td>
                <td className="px-3 py-2 text-center">
                  {r.has_810 ? <span className="font-bold" style={{ color: "var(--success-light)" }}>✓</span>
                    : <span style={{ color: "var(--ct-text-muted)", opacity: 0.5 }}>—</span>}
                </td>
                <td className="px-3 py-2" style={{ color: "var(--ct-text-secondary)" }}>{r.status}</td>
                <td className="px-3 py-2">
                  {r.exceptions.map((f) => (
                    <span key={f} title={EXCEPTIONS[f]}
                      className={`inline-flex mr-1 mb-0.5 px-1.5 py-0.5 rounded text-xs font-medium border ${CANT_GENERATE.has(f)
                        ? "bg-red-50 text-red-700 border-red-200" : "bg-amber-50 text-amber-700 border-amber-200"}`}>
                      {words(f)}
                    </span>
                  ))}
                </td>
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  );
}

// After-billing checks on bills made but not posted. Each is a flag: if the
// bill is fine, post it; if not, revert, fix the cause and generate again.
// Holds (red) stop posting until approved on the bill, or reverted.
const HOLD_WORDS: Record<string, string> = {
  sub_due_days_differ_from_master: "Sub due days differ (hold)",
  contracts_cover_same_days: "Contracts cover same days (hold)",
  no_customer_id: "No customer ID (hold)",
  esi_has_two_active_customer_ids: "Two active customer IDs (hold)",
  bundled_and_non_bundled_contracts: "Bundled and non-bundled (hold)",
};

function GeneratedBills({ data, filter, onFilter, loading, onRefresh }: {
  data: GeneratedData | null;
  filter: string;
  onFilter: (f: string) => void;
  loading: boolean;
  onRefresh: () => Promise<void>;
}) {
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [busy, setBusy]         = useState(false);
  const [error, setError]       = useState("");
  const [outcome, setOutcome]   = useState<Outcome | null>(null);
  const [admin, setAdmin] = useState(false);
  useEffect(() => { setAdmin(isAdmin()); }, []);

  const rows = data?.rows ?? [];
  const counts = data?.counts ?? {};
  const holds = new Set(data?.holds ?? []);
  const open = data?.open ?? {};
  const label = (f: string) => HOLD_WORDS[f] ?? data?.checks.find((c) => c.key === f)?.label ?? words(f);
  const keys = [
    ...(data?.holds ?? []).filter((f) => counts[f]),
    ...(data?.checks ?? []).map((c) => c.key).filter((k) => !(k in open)),
  ];

  const chosen = rows.filter((r) => selected.has(r.id));
  const allSelected = rows.length > 0 && chosen.length === rows.length;
  const heldChosen = chosen.filter((r) => r.holds.length > 0).length;
  const cols = 8;

  const toggle = (id: number) => setSelected((prev) => {
    const next = new Set(prev);
    if (next.has(id)) next.delete(id); else next.add(id);
    return next;
  });
  const toggleAll = () => setSelected((prev) => {
    const next = new Set(prev);
    for (const r of rows) { if (allSelected) next.delete(r.id); else next.add(r.id); }
    return next;
  });
  const pickFilter = (f: string) => { onFilter(f); setSelected(new Set()); setOutcome(null); };

  const run = async (verb: string, url: string, body: object, question: string, idOf: (r: GeneratedBill) => number) => {
    if (!window.confirm(question)) return;
    setBusy(true);
    setError("");
    setOutcome(null);
    try {
      const res = await api.post(url, body);
      const labels = new Map(chosen.map((r) => [idOf(r), `${r.invoice_number} (${r.esi_id})`]));
      const results: { id: number; success: boolean; reason?: string }[] = res.data.results;
      setSelected(new Set());
      setOutcome({
        verb,
        succeeded: res.data.succeeded,
        skipped: results.filter((x) => !x.success)
          .map((x) => ({ id: x.id, label: labels.get(x.id) ?? String(x.id), reason: x.reason ?? "" })),
      });
      await onRefresh();
    } catch (e: any) {
      const d = e?.response?.data?.detail;
      setError(typeof d === "string" ? d : `${verb} failed.`);
    } finally {
      setBusy(false);
    }
  };

  const n = chosen.length;
  const plural = n === 1 ? "" : "s";
  const post = () => run("Posted", "/billing-engine/invoices/bulk-post", { invoice_ids: chosen.map((r) => r.id) },
    `Post ${n} bill${plural}?\n\nPosted bills go on the customer's account and can be printed, mailed and emailed.` +
    (heldChosen ? `\n\n${heldChosen} of them have a hold and will be skipped.` : ""), (r) => r.id);
  const revert = () => run("Reverted", "/admin/billing-periods/bulk-revert",
    { billing_period_ids: chosen.map((r) => r.billing_period_id) },
    `Revert ${n} bill${plural}?\n\nEach bill is deleted and its period goes back to Ready to generate. ` +
    "Fix the cause first, or the exception comes back.", (r) => r.billing_period_id);

  const check = data?.checks.find((c) => c.key === filter);

  return (
    <div className="overflow-x-auto">
      <div className="px-3 py-2.5 flex flex-wrap items-center gap-2 border-b" style={{ borderColor: "var(--ct-border-subtle)" }}>
        <Chip active={filter === ALL} label="All" count={data?.all ?? 0} onClick={() => pickFilter(ALL)} />
        <Chip active={filter === NONE} label="No exceptions" count={counts[NONE] ?? 0} onClick={() => pickFilter(NONE)} />
        {keys.map((f) => (
          <Chip key={f} active={filter === f} label={label(f)} count={counts[f] ?? 0}
            warn={holds.has(f)} onClick={() => pickFilter(f)} />
        ))}
      </div>
      {Object.keys(open).length > 0 && (
        <div className="px-3 py-2 text-xs border-b" style={{ borderColor: "var(--ct-border-subtle)", color: "var(--ct-text-muted)" }}>
          Not checked yet: {Object.entries(open).map(([k, why]) => `${label(k)} (${why})`).join(" · ")}
        </div>
      )}
      <div className="px-3 py-2.5 flex flex-wrap items-center gap-3 text-xs border-b" style={{ borderColor: "var(--ct-border-subtle)", color: "var(--ct-text-muted)" }}>
        <button
          onClick={post}
          disabled={busy || loading || n === 0}
          className="px-3 py-1.5 rounded-[var(--r-sm)] font-medium disabled:opacity-40"
          style={{ background: "var(--accent-light)", color: "#fff" }}
        >
          {busy ? "Working…" : `Post selected (${n})`}
        </button>
        {admin && (
          <button
            onClick={revert}
            disabled={busy || loading || n === 0}
            className="px-3 py-1.5 rounded-[var(--r-sm)] font-medium border disabled:opacity-40"
            style={{ borderColor: "var(--ct-border-default)", color: "var(--ct-text-secondary)" }}
          >
            {`Revert selected (${n})`}
          </button>
        )}
        <span>
          {check ? `Check ${check.number} of the after-billing list. ` : ""}
          {holds.has(filter) ? "A hold: approve it on the bill, or revert and fix the cause." :
            "Pick an exception to check those bills. If they're fine, select all and post; if not, fix the cause and revert."}
          {!admin && " Reverting needs an admin login."}
        </span>
      </div>
      {data && data.total > rows.length && (
        <div className="px-3 py-2 text-xs border-b" style={{ borderColor: "var(--ct-border-subtle)", color: "var(--ct-text-muted)" }}>
          Showing the newest {rows.length} of {data.total} bills. Narrow the dates to see the rest.
        </div>
      )}
      {error && (
        <div className="px-3 py-2 text-xs" style={{ background: "var(--danger-light-tint)", color: "var(--danger-light)" }}>{error}</div>
      )}
      {outcome && (
        <div className="px-3 py-2 text-xs border-b" style={{ borderColor: "var(--ct-border-subtle)", color: "var(--ct-text-secondary)" }}>
          <p>{outcome.succeeded} {outcome.verb.toLowerCase()}, {outcome.skipped.length} skipped.</p>
          {outcome.skipped.length > 0 && (
            <ul className="mt-1 max-h-40 overflow-y-auto" style={{ color: "var(--danger-light)" }}>
              {outcome.skipped.map((s) => <li key={s.id}>{s.label}: {s.reason}</li>)}
            </ul>
          )}
        </div>
      )}
      <table className="w-full text-xs">
        <thead className="border-b" style={{ background: "var(--ct-surface-hover)", borderColor: "var(--ct-border-subtle)" }}>
          <tr>
            <th className="px-3 py-2.5 text-left w-8">
              <input type="checkbox" aria-label="Select all bills" checked={allSelected}
                disabled={busy || loading || rows.length === 0} onChange={toggleAll} />
            </th>
            <th className="px-3 py-2.5 text-left font-medium" style={{ color: "var(--ct-text-muted)" }}>Bill</th>
            <th className="px-3 py-2.5 text-left font-medium" style={{ color: "var(--ct-text-muted)" }}>ESI ID</th>
            <th className="px-3 py-2.5 text-left font-medium" style={{ color: "var(--ct-text-muted)" }}>Service Period</th>
            <th className="px-3 py-2.5 text-right font-medium" style={{ color: "var(--ct-text-muted)" }}>Usage (kWh)</th>
            <th className="px-3 py-2.5 text-right font-medium" style={{ color: "var(--ct-text-muted)" }}>Current</th>
            <th className="px-3 py-2.5 text-right font-medium" style={{ color: "var(--ct-text-muted)" }}>Amount Due</th>
            <th className="px-3 py-2.5 text-left font-medium" style={{ color: "var(--ct-text-muted)" }}>Exceptions</th>
          </tr>
        </thead>
        <tbody className="divide-y" style={{ borderColor: "var(--ct-border-subtle)" }}>
          {loading ? (
            <EmptyRow cols={cols} msg="Loading…" />
          ) : rows.length === 0 ? (
            <EmptyRow cols={cols} msg="No bills waiting to post here." />
          ) : (
            rows.map((r) => (
              <tr key={r.id} className="transition-colors hover:bg-[var(--ct-surface-hover)]">
                <td className="px-3 py-2">
                  <input type="checkbox" aria-label={`Select bill ${r.invoice_number}`}
                    checked={selected.has(r.id)} disabled={busy || loading} onChange={() => toggle(r.id)} />
                </td>
                <td className="px-3 py-2 font-mono">
                  <Link href={`/billing/periods/${r.billing_period_id}`} className="hover:underline" style={{ color: "var(--accent-light)" }}>
                    {r.invoice_number}
                  </Link>
                </td>
                <td className="px-3 py-2 font-mono" style={{ color: "var(--ct-text-secondary)" }}>{r.esi_id}</td>
                <td className="px-3 py-2 whitespace-nowrap" style={{ color: "var(--ct-text-secondary)" }}>
                  {period(r.service_start, r.service_end)}
                </td>
                <td className="px-3 py-2 text-right" style={{ color: "var(--ct-text-secondary)" }}>{fmt(r.usage_kwh, 2)}</td>
                <td className="px-3 py-2 text-right" style={{ color: "var(--ct-text-secondary)" }}>{fmt(r.total_amount, 2)}</td>
                <td className="px-3 py-2 text-right" style={{ color: "var(--ct-text-secondary)" }}>{fmt(r.amount_due, 2)}</td>
                <td className="px-3 py-2">
                  {r.exceptions.map((f) => (
                    <span key={f}
                      className={`inline-flex mr-1 mb-0.5 px-1.5 py-0.5 rounded text-xs font-medium border ${holds.has(f)
                        ? "bg-red-50 text-red-700 border-red-200" : "bg-amber-50 text-amber-700 border-amber-200"}`}>
                      {label(f)}
                    </span>
                  ))}
                </td>
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  );
}

// ── page ──────────────────────────────────────────────────────────────────────

export default function BillingReviewPage() {
  const [bucket, setBucket]         = useState<BucketKey>("ready");
  const [unknownKind, setUnknownKind] = useState<UnknownKey>("unmatched");

  // 867 received dates; blank = the server's default, the last 12 months.
  const [dateFrom, setDateFrom]     = useState("");
  const [dateTo, setDateTo]         = useState("");
  const [filter, setFilter]         = useState<string>(ALL);
  const [genFilter, setGenFilter]   = useState<string>(ALL);
  const [quietDays, setQuietDays]   = useState(30);

  const [unmatched, setUnmatched]   = useState<UnmatchedEsi[]>([]);
  const [unknown, setUnknown]       = useState<UnknownCharge[]>([]);
  const [no867, setNo867]           = useState<{ rows: No867[]; total: number }>({ rows: [], total: 0 });
  const [quiet, setQuiet]           = useState<{ rows: NoTransactions[]; total: number }>({ rows: [], total: 0 });
  const [ready, setReady]           = useState<ReadyData | null>(null);
  const [generated, setGenerated]   = useState<GeneratedData | null>(null);
  const [loading, setLoading]       = useState(true);
  const [error, setError]           = useState("");

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError("");
    const dates = { date_from: dateFrom || undefined, date_to: dateTo || undefined };
    try {
      const [r1, r2, r3, r4, r5, r6] = await Promise.all([
        api.get("/billing-engine/review/unmatched-esi"),
        api.get("/billing-engine/review/unknown-charges"),
        api.get("/billing-engine/review/ready-to-generate", { params: { ...dates, exception: filter || undefined } }),
        api.get("/billing-engine/review/810-without-867", { params: dates }),
        api.get("/billing-engine/review/no-transactions", { params: { days: quietDays } }),
        api.get("/billing-engine/review/generated", { params: { ...dates, exception: genFilter || undefined } }),
      ]);
      setGenerated(r6.data);
      setUnmatched(r1.data);
      setUnknown(r2.data);
      setReady(r3.data);
      if (!dateFrom) setDateFrom(r3.data.date_from);
      if (!dateTo) setDateTo(r3.data.date_to);
      setNo867(r4.data);
      setQuiet(r5.data);
    } catch (e: any) {
      const d = e?.response?.data?.detail;
      setError(typeof d === "string" ? d : "Failed to load review data.");
    } finally {
      setLoading(false);
    }
  }, [dateFrom, dateTo, filter, genFilter, quietDays]);

  useEffect(() => { loadAll(); }, [loadAll]);

  const unknownCount = unmatched.length + unknown.length + no867.total + quiet.total;
  const BUCKETS: { key: BucketKey; label: string; count: number }[] = [
    { key: "ready",   label: "Ready to generate", count: ready?.all ?? 0 },
    { key: "generated", label: "Generated, not posted", count: generated?.all ?? 0 },
    { key: "unknown", label: "Unknown",           count: unknownCount },
  ];
  const dateInput = "px-2 py-1 rounded-[var(--r-sm)] border text-xs";

  return (
    <BillingEngineLayout title="Billing Review">
      {/* header */}
      <div className="mb-6 flex items-start justify-between">
        <div>
          <h2 className="text-base font-semibold" style={{ color: "var(--ct-text-primary)" }}>Billing Review</h2>
          <p className="text-xs mt-0.5" style={{ color: "var(--ct-text-muted)" }}>
            Check the exceptions, then generate the bills. Check the generated bills, then post them. Unknown holds what can&apos;t be billed yet.
          </p>
        </div>
        <button
          onClick={loadAll}
          disabled={loading}
          className="flex items-center gap-1.5 px-3 py-1.5 text-xs rounded-[var(--r-sm)] border disabled:opacity-40 transition-colors hover:bg-[var(--ct-surface-hover)]"
          style={{ color: "var(--ct-text-secondary)", borderColor: "var(--ct-border-default)" }}
        >
          {loading ? <Spinner /> : (
            <svg className="w-3.5 h-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2}
                d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
            </svg>
          )}
          Refresh
        </button>
      </div>

      {/* 867 received dates: what the buckets count */}
      <div className="mb-4 flex flex-wrap items-center gap-2 text-xs" style={{ color: "var(--ct-text-secondary)" }}>
        <span>867 received from</span>
        <input type="date" aria-label="867 received from" value={dateFrom} className={dateInput}
          style={{ borderColor: "var(--ct-border-default)", background: "var(--ct-surface)", color: "var(--ct-text-primary)" }}
          onChange={(e) => e.target.value && setDateFrom(e.target.value)} />
        <span>to</span>
        <input type="date" aria-label="867 received to" value={dateTo} className={dateInput}
          style={{ borderColor: "var(--ct-border-default)", background: "var(--ct-surface)", color: "var(--ct-text-primary)" }}
          onChange={(e) => e.target.value && setDateTo(e.target.value)} />
        <button onClick={() => { setDateFrom(""); setDateTo(""); }} className="underline" style={{ color: "var(--ct-text-muted)" }}>
          Last 12 months
        </button>
      </div>

      {error && (
        <div className="mb-4 px-4 py-3 rounded-[var(--r-md)] border text-sm" style={{ background: "var(--danger-light-tint)", borderColor: "var(--danger-light-tint)", color: "var(--danger-light)" }}>
          {error}
        </div>
      )}

      <div className="rounded-[var(--r-lg)] border overflow-hidden" style={{ background: "var(--ct-surface)", borderColor: "var(--ct-border-default)" }}>
        {/* buckets */}
        <div className="flex border-b" style={{ borderColor: "var(--ct-border-default)", background: "var(--ct-surface-hover)" }}>
          {BUCKETS.map((b) => (
            <button
              key={b.key}
              onClick={() => setBucket(b.key)}
              className="flex items-center px-5 py-3 text-sm font-medium transition-colors border-b-2 -mb-px"
              style={bucket === b.key
                ? { borderColor: "var(--accent-light)", color: "var(--accent-light)", background: "var(--ct-surface)" }
                : { borderColor: "transparent", color: "var(--ct-text-muted)" }}
            >
              {b.label}
              <Badge count={b.count} loading={loading} />
            </button>
          ))}
        </div>

        <div>
          {bucket === "ready" && (
            <ReadyToGenerate data={ready} filter={filter} onFilter={setFilter} loading={loading} onRefresh={loadAll} />
          )}
          {bucket === "generated" && (
            <GeneratedBills data={generated} filter={genFilter} onFilter={setGenFilter} loading={loading} onRefresh={loadAll} />
          )}
          {bucket === "unknown" && (
            <>
              <div className="px-3 py-2.5 flex flex-wrap items-center gap-2 border-b" style={{ borderColor: "var(--ct-border-subtle)" }}>
                <Chip active={unknownKind === "unmatched"} label="Unmatched ESI IDs" count={unmatched.length}
                  onClick={() => setUnknownKind("unmatched")} />
                <Chip active={unknownKind === "charges"} label="Unknown charge codes" count={unknown.length}
                  onClick={() => setUnknownKind("charges")} />
                <Chip active={unknownKind === "no867"} label="810 with no 867" count={no867.total}
                  onClick={() => setUnknownKind("no867")} />
                <Chip active={unknownKind === "quiet"} label={`No 867 for ${quietDays}+ days`} count={quiet.total}
                  onClick={() => setUnknownKind("quiet")} />
              </div>
              {unknownKind === "unmatched" && <UnmatchedTable rows={unmatched} loading={loading} onRefresh={loadAll} />}
              {unknownKind === "charges" && <UnknownChargesTable rows={unknown} loading={loading} />}
              {unknownKind === "no867" && <No867Table rows={no867.rows} total={no867.total} loading={loading} />}
              {unknownKind === "quiet" &&
                <QuietTable rows={quiet.rows} total={quiet.total} days={quietDays} onDays={setQuietDays} loading={loading} />}
            </>
          )}
        </div>
      </div>
    </BillingEngineLayout>
  );
}

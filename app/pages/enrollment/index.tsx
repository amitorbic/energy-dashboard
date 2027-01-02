import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/router";
import Layout from "../../components/Layout";
import api from "../../utils/api";

interface PendingRecord {
  sid: number;
  esiid: string | null;
  customer_name: string;
  broker_code: string;
  broker_name: string | null;
  start_date: string | null;
  term: string | null;
  contract_rate: string | null;
  meter_fees: string | null;
  lmp: number | null;
  bundled?: number | null;
  tax_exempt: string | null;
  customer_email: string | null;
  contract_no: string | null;
  date_modified: string | null;
  commission: string | null;
  plan_group: string | null;
  suggested_plan: string | null;
  suggested_plan_name: string | null;
  paired_plan: string | null;
  paired_plan_name: string | null;
  type_of_contract: string | null;
  mvi?: number | boolean | null;
  pmvi?: number | boolean | null;
  switch_flag?: number | boolean | null;
  enrol_type?: string | null;
  own_start?: string | null;
  effective_start_date?: string | null;
  not_signed?: boolean;
  not_listed?: boolean;
}

interface HeldRecord {
  sid: number;
  esiid: string;
  customer_name: string;
  start_date: string;
  own_start: string | null;
  sends_on: string;
}

interface EnrollIssue {
  sid: number;
  esi_id: string;
  customer_name: string;
  reason: string;
}

// The two batch endpoints answer a refusal with {message, skipped, finished_sids}.
function errorText(e: any, fallback: string): string {
  const d = e?.response?.data?.detail;
  return (typeof d === "string" ? d : d?.message) || fallback;
}

function IssueList({ title, items, tone }: { title: string; items: EnrollIssue[]; tone: "amber" | "info" }) {
  if (!items.length) return null;
  return (
    <div className="text-sm px-4 py-3 rounded-[var(--r-md)]" style={{ background: `var(--${tone}-light-tint)`, color: `var(--${tone}-light)` }}>
      <div className="font-semibold">{title}</div>
      <ul className="list-disc list-inside space-y-0.5 mt-1 text-xs">
        {items.map((s, i) => (
          <li key={i}>
            <span className="font-mono">{s.esi_id || "No ESI ID"}</span>
            {s.customer_name ? ` (${s.customer_name})` : ""}: {s.reason}
          </li>
        ))}
      </ul>
    </div>
  );
}

const ERCOT_BASE_TYPES = new Set(["New", "now", "Addition"]);
const INTERNAL_ONLY_TYPES = new Set(["Renewal", "B&E", "Blend & Extend"]);

// Assignment is split, not bucketed: MVI/Switch involved -> ERCOT (814
// required, per docs/ENROLLMENT_RULES.md); plain ownership change with
// neither ticked -> internal-only. mvi/pmvi/switch_flag come straight off
// confirmation_log via GET /enrollment-engine/pending.
function assignmentNeedsErcot(r: PendingRecord) {
  return !!(r.mvi || r.pmvi || r.switch_flag);
}

function typeBadge(r: PendingRecord) {
  const v = r.type_of_contract || "New";
  const label = v === "now" ? "New" : v;
  const suffix = v === "Assignment" ? (assignmentNeedsErcot(r) ? " · MVI/Switch" : " · Internal") : "";
  return (
    <span
      className="inline-block px-1.5 py-0.5 rounded-[var(--r-sm)] text-xs font-medium"
      style={{ background: "var(--accent-light-tint)", color: "var(--accent-light)" }}
    >
      {label}{suffix}{r.bundled ? " · Bundled" : ""}
    </span>
  );
}

function todayMinus(days: number): string {
  const d = new Date();
  d.setDate(d.getDate() - days);
  return d.toISOString().slice(0, 10);
}

function EnrollmentNav() {
  const router = useRouter();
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
      {links.map((l) => {
        const active = router.pathname === l.href;
        return (
          <Link
            key={l.href}
            href={l.href}
            className="px-4 py-2 text-sm font-medium rounded-t transition-colors -mb-px"
            style={
              active
                ? { background: "var(--ct-surface)", borderLeft: "1px solid var(--ct-border-default)", borderRight: "1px solid var(--ct-border-default)", borderTop: "1px solid var(--ct-border-default)", borderBottom: "1px solid var(--ct-surface)", color: "var(--accent-light)" }
                : { color: "var(--ct-text-muted)" }
            }
          >
            {l.label}
          </Link>
        );
      })}
    </div>
  );
}

// One confirmation can cover several ESI IDs; this changes the start of one.
function StartDate({ rec, label, onSaved }: {
  rec: { sid: number; esiid: string | null; own_start?: string | null };
  label: string;
  onSaved: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [kind, setKind] = useState("date");
  const [day, setDay] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const field = { background: "var(--ct-surface)", color: "var(--ct-text-primary)", borderColor: "var(--ct-border-default)" };

  async function save() {
    setBusy(true);
    setErr("");
    try {
      await api.post("/enrollment-engine/start-date", {
        sid: rec.sid, esi_id: rec.esiid, start_type: kind, start_date: kind === "date" ? day : null,
      });
      setOpen(false);
      onSaved();
    } catch (e: any) {
      setErr(errorText(e, "Could not save the start date"));
    } finally {
      setBusy(false);
    }
  }

  if (!open) {
    return (
      <span onClick={(e) => e.stopPropagation()}>
        {label}
        {rec.own_start && <span style={{ color: "var(--ct-text-muted)" }}> (own date)</span>}
        {rec.esiid && (
          <button onClick={() => setOpen(true)} className="ml-2 underline" style={{ color: "var(--accent-light)" }}>Change</button>
        )}
      </span>
    );
  }
  return (
    <div onClick={(e) => e.stopPropagation()} className="flex flex-wrap items-center gap-1">
      <select aria-label="Start" value={kind} onChange={(e) => setKind(e.target.value)} className="rounded-[var(--r-sm)] px-1 py-1 border" style={field}>
        <option value="date">On a date</option>
        <option value="asap">As soon as possible</option>
        <option value="meter_read">Next meter read</option>
        {rec.own_start && <option value="confirmation">As on the confirmation</option>}
      </select>
      {kind === "date" && (
        <input aria-label="Start date" type="date" value={day} onChange={(e) => setDay(e.target.value)} className="rounded-[var(--r-sm)] px-1 py-1 border" style={field} />
      )}
      <button onClick={save} disabled={busy || (kind === "date" && !day)} className="px-2 py-1 rounded-[var(--r-sm)] font-medium disabled:opacity-50" style={{ background: "var(--accent-light)", color: "var(--accent-light-on-solid)" }}>
        {busy ? "Saving…" : "Save"}
      </button>
      <button onClick={() => { setOpen(false); setErr(""); }} className="px-1 py-1 underline">Close</button>
      {err && <span style={{ color: "var(--danger-light)" }}>{err}</span>}
    </div>
  );
}

const TH = "px-3 py-2 text-left font-medium uppercase tracking-wider";
const thStyle = { color: "var(--ct-text-muted)" };

function RecordTable({
  records,
  selected,
  onToggleRow,
  onToggleAll,
  selectAllRef,
  onStartSaved,
}: {
  records: PendingRecord[];
  selected: Set<number>;
  onToggleRow: (sid: number) => void;
  onToggleAll: () => void;
  selectAllRef: React.RefObject<HTMLInputElement | null>;
  onStartSaved: () => void;
}) {
  const allSelected = records.length > 0 && records.every((r) => selected.has(r.sid));

  function fmtRate(val: string | null) {
    if (!val) return "—";
    const n = parseFloat(val);
    return isNaN(n) ? val : `${n.toFixed(2)}¢`;
  }
  function fmtFee(val: string | null) {
    if (!val || val === "0" || val === "0.00") return "$0";
    return val.startsWith("$") ? val : `$${val}`;
  }

  return (
    <div className="overflow-x-auto rounded-[var(--r-lg)] border" style={{ borderColor: "var(--ct-border-default)" }}>
      <table className="min-w-full text-xs" style={{ color: "var(--ct-text-secondary)" }}>
        <thead className="border-b" style={{ background: "var(--ct-surface-hover)", borderColor: "var(--ct-border-default)" }}>
          <tr>
            <th className="px-3 py-2 text-left">
              <input ref={selectAllRef} type="checkbox" checked={allSelected} onChange={onToggleAll} className="rounded" />
            </th>
            <th className={`${TH} whitespace-nowrap`} style={thStyle}>ESI ID</th>
            <th className={TH} style={thStyle}>Customer</th>
            <th className={TH} style={thStyle}>Broker</th>
            <th className={TH} style={thStyle}>Type</th>
            <th className={`${TH} whitespace-nowrap`} style={thStyle}>Rate</th>
            <th className={TH} style={thStyle}>Term</th>
            <th className={`${TH} whitespace-nowrap`} style={thStyle}>Start Date</th>
            <th className={`${TH} whitespace-nowrap`} style={thStyle}>Meter Fee</th>
            <th className={TH} style={thStyle}>Plan</th>
            <th className={`${TH} whitespace-nowrap`} style={thStyle}>Paired Plan</th>
            <th className={TH} style={thStyle}>LMP</th>
          </tr>
        </thead>
        <tbody className="divide-y" style={{ background: "var(--ct-surface)" }}>
          {records.map((rec) => {
            const isSelected = selected.has(rec.sid);
            return (
              <tr
                key={`${rec.sid}-${rec.esiid ?? ""}`}
                onClick={() => onToggleRow(rec.sid)}
                className={`cursor-pointer transition-colors border-b ${isSelected ? "" : "hover:bg-[var(--ct-surface-hover)]"}`}
                style={{
                  borderColor: "var(--ct-border-subtle)",
                  background: isSelected ? "var(--accent-light-tint)" : undefined,
                }}
              >
                <td className="px-3 py-2">
                  <input
                    type="checkbox"
                    checked={isSelected}
                    onChange={() => onToggleRow(rec.sid)}
                    onClick={(e) => e.stopPropagation()}
                    className="rounded"
                  />
                </td>
                <td className="px-3 py-2 font-mono whitespace-nowrap">
                  {rec.esiid || "—"}
                  {rec.not_listed && <div className="text-xs font-sans" style={{ color: "var(--amber-light)" }}>Review: not in the ERCOT list</div>}
                </td>
                <td className="px-3 py-2 max-w-[180px] truncate" title={rec.customer_name}>
                  {rec.customer_name}
                  {rec.not_signed && <div className="text-xs" style={{ color: "var(--amber-light)" }}>Not marked signed</div>}
                </td>
                <td className="px-3 py-2 whitespace-nowrap">
                  <span className="font-medium">{rec.broker_code}</span>
                  {rec.broker_name && <span className="ml-1" style={{ color: "var(--ct-text-muted)" }}>· {rec.broker_name}</span>}
                </td>
                <td className="px-3 py-2 whitespace-nowrap">{typeBadge(rec)}</td>
                <td className="px-3 py-2 whitespace-nowrap tabular-nums">{fmtRate(rec.contract_rate)}</td>
                <td className="px-3 py-2 whitespace-nowrap">{rec.term ? `${rec.term}mo` : "—"}</td>
                <td className="px-3 py-2 whitespace-nowrap">
                  <StartDate rec={rec} label={rec.own_start === "meter_read" ? "Next meter read" : rec.start_date || "—"} onSaved={onStartSaved} />
                </td>
                <td className="px-3 py-2 whitespace-nowrap tabular-nums">{fmtFee(rec.meter_fees)}</td>
                <td className="px-3 py-2 whitespace-nowrap">
                  {rec.suggested_plan ? (
                    <span title={rec.suggested_plan_name || ""} className="font-medium" style={{ color: "var(--accent-light)" }}>
                      {rec.suggested_plan}
                    </span>
                  ) : (
                    <span style={{ color: "var(--ct-text-muted)" }}>—</span>
                  )}
                </td>
                <td className="px-3 py-2 whitespace-nowrap">
                  {rec.paired_plan ? (
                    <span title={rec.paired_plan_name || ""} style={{ color: "var(--accent-light)" }}>
                      {rec.paired_plan}
                    </span>
                  ) : (
                    <span style={{ color: "var(--ct-text-muted)" }}>—</span>
                  )}
                </td>
                <td className="px-3 py-2">
                  {rec.lmp ? (
                    <span
                      className="inline-block px-1.5 py-0.5 rounded-[var(--r-sm)] text-xs font-medium"
                      style={{ background: "var(--accent-light-tint)", color: "var(--accent-light)" }}
                    >
                      LMP
                    </span>
                  ) : (
                    <span style={{ color: "var(--ct-text-muted)" }}>—</span>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export default function EnrollmentEngine() {
  const [dateFrom, setDateFrom] = useState(todayMinus(7));
  const [dateTo, setDateTo] = useState(todayMinus(0));
  const [brokerFilter, setBrokerFilter] = useState("");
  const [records, setRecords] = useState<PendingRecord[]>([]);
  const [held, setHeld] = useState<HeldRecord[]>([]);
  const [selectedErcot, setSelectedErcot] = useState<Set<number>>(new Set());
  const [selectedInternal, setSelectedInternal] = useState<Set<number>>(new Set());
  const [loading, setLoading] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [creatingInternal, setCreatingInternal] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);
  const [skipped, setSkipped] = useState<EnrollIssue[]>([]);
  const [notes, setNotes] = useState<EnrollIssue[]>([]);
  const selectAllErcotRef = useRef<HTMLInputElement>(null);
  const selectAllInternalRef = useRef<HTMLInputElement>(null);

  const ercotRecords = records.filter((r) => {
    if (!r.type_of_contract || ERCOT_BASE_TYPES.has(r.type_of_contract)) return true;
    if (r.type_of_contract === "Assignment") return assignmentNeedsErcot(r);
    return false;
  });
  const internalRecords = records.filter((r) => {
    if (r.type_of_contract === null) return false;
    if (INTERNAL_ONLY_TYPES.has(r.type_of_contract)) return true;
    if (r.type_of_contract === "Assignment") return !assignmentNeedsErcot(r);
    return false;
  });

  const brokers = Array.from(
    new Map(records.map((r) => [r.broker_code, r.broker_name || r.broker_code])).entries()
  ).sort((a, b) => a[0].localeCompare(b[0]));

  const ercotVisible = brokerFilter ? ercotRecords.filter((r) => r.broker_code === brokerFilter) : ercotRecords;
  const internalVisible = brokerFilter ? internalRecords.filter((r) => r.broker_code === brokerFilter) : internalRecords;

  // Sync select-all indeterminate state for each table
  useEffect(() => {
    if (!selectAllErcotRef.current) return;
    const sids = ercotVisible.map((r) => r.sid);
    const sel = sids.filter((s) => selectedErcot.has(s));
    selectAllErcotRef.current.indeterminate = sel.length > 0 && sel.length < sids.length;
  }, [selectedErcot, ercotVisible]);

  useEffect(() => {
    if (!selectAllInternalRef.current) return;
    const sids = internalVisible.map((r) => r.sid);
    const sel = sids.filter((s) => selectedInternal.has(s));
    selectAllInternalRef.current.indeterminate = sel.length > 0 && sel.length < sids.length;
  }, [selectedInternal, internalVisible]);

  async function loadRecords() {
    setLoading(true);
    setError(null);
    setSuccessMsg(null);
    setSelectedErcot(new Set());
    setSelectedInternal(new Set());
    setSkipped([]);
    setNotes([]);
    setLoaded(false);
    try {
      const params: Record<string, string> = {};
      if (dateFrom) params.date_from = dateFrom;
      if (dateTo) params.date_to = dateTo;
      const res = await api.get("/enrollment-engine/pending", { params });
      setRecords(res.data.records || []);
      setHeld(res.data.held_for_future_records || []);
      setLoaded(true);
    } catch (e: any) {
      setError(e?.response?.data?.detail || "Failed to load records");
    } finally {
      setLoading(false);
    }
  }

  function toggleErcotRow(sid: number) {
    setSelectedErcot((prev) => {
      const next = new Set(prev);
      next.has(sid) ? next.delete(sid) : next.add(sid);
      return next;
    });
  }

  function toggleAllErcot() {
    const sids = ercotVisible.map((r) => r.sid);
    const allSel = sids.every((s) => selectedErcot.has(s));
    setSelectedErcot((prev) => {
      const next = new Set(prev);
      if (allSel) sids.forEach((s) => next.delete(s));
      else sids.forEach((s) => next.add(s));
      return next;
    });
  }

  function toggleInternalRow(sid: number) {
    setSelectedInternal((prev) => {
      const next = new Set(prev);
      next.has(sid) ? next.delete(sid) : next.add(sid);
      return next;
    });
  }

  function toggleAllInternal() {
    const sids = internalVisible.map((r) => r.sid);
    const allSel = sids.every((s) => selectedInternal.has(s));
    setSelectedInternal((prev) => {
      const next = new Set(prev);
      if (allSel) sids.forEach((s) => next.delete(s));
      else sids.forEach((s) => next.add(s));
      return next;
    });
  }

  // Takes finished confirmations off the list; skipped ones stay to be fixed.
  function applyResult(d: any) {
    const finished = new Set<number>(d?.finished_sids || []);
    setSkipped(d?.skipped || []);
    setNotes(d?.notes || []);
    setRecords((prev) => prev.filter((r) => !finished.has(r.sid)));
    setSelectedErcot(new Set());
    setSelectedInternal(new Set());
  }

  function applyRefusal(e: any, fallback: string) {
    setError(errorText(e, fallback));
    const d = e?.response?.data?.detail;
    if (d?.skipped) applyResult(d);
  }

  async function generateMassRoll() {
    const sids = Array.from(selectedErcot);
    if (!sids.length) return;
    setGenerating(true);
    setError(null);
    setSuccessMsg(null);
    setSkipped([]);
    setNotes([]);
    try {
      const res = await api.post(
        "/enrollment-engine/generate-masterroll",
        { record_sids: sids, date_from: dateFrom || null, date_to: dateTo || null }
      );
      const { filename, file, batch_no, inserted } = res.data;
      const bytes = Uint8Array.from(atob(file), (c) => c.charCodeAt(0));
      const url = URL.createObjectURL(new Blob([bytes]));
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      a.click();
      URL.revokeObjectURL(url);

      applyResult(res.data);
      setSuccessMsg(
        `Batch #${batch_no}: ${inserted} ESI ID${inserted !== 1 ? "s" : ""} enrolled. File: ${filename}`
      );
    } catch (e: any) {
      applyRefusal(e, "Generation failed");
    } finally {
      setGenerating(false);
    }
  }

  async function createInternalBatch() {
    const sids = Array.from(selectedInternal);
    if (!sids.length) return;
    setCreatingInternal(true);
    setError(null);
    setSuccessMsg(null);
    setSkipped([]);
    setNotes([]);
    try {
      const res = await api.post("/enrollment-engine/create-internal-batch", { record_sids: sids });
      const { batch_no, inserted } = res.data;
      applyResult(res.data);
      if (batch_no) {
        setSuccessMsg(
          `Internal batch #${batch_no}: ${inserted} ESI ID${inserted !== 1 ? "s" : ""} processed. See Batch History.`
        );
      } else {
        setError("Nothing was processed");
      }
    } catch (e: any) {
      applyRefusal(e, "Failed to create internal batch");
    } finally {
      setCreatingInternal(false);
    }
  }

  const ercotSelectedCount = Array.from(selectedErcot).filter((s) =>
    ercotVisible.some((r) => r.sid === s)
  ).length;
  const internalSelectedCount = Array.from(selectedInternal).filter((s) =>
    internalVisible.some((r) => r.sid === s)
  ).length;

  return (
    <Layout title="Enrollment">
      <div className="space-y-4">
        <EnrollmentNav />

        {/* Filter bar */}
        <div className="rounded-[var(--r-lg)] border p-4 flex flex-wrap gap-3 items-end" style={{ background: "var(--ct-surface)", borderColor: "var(--ct-border-default)" }}>
          <div>
            <label className="block text-xs mb-1" style={{ color: "var(--ct-text-muted)" }}>Start Date From</label>
            <input
              type="date"
              value={dateFrom}
              onChange={(e) => setDateFrom(e.target.value)}
              className="rounded-[var(--r-sm)] px-2 py-1.5 text-sm border focus:outline-none focus:border-[var(--accent-light)]"
              style={{ background: "var(--ct-surface)", color: "var(--ct-text-primary)", borderColor: "var(--ct-border-default)" }}
            />
          </div>
          <div>
            <label className="block text-xs mb-1" style={{ color: "var(--ct-text-muted)" }}>Start Date To</label>
            <input
              type="date"
              value={dateTo}
              onChange={(e) => setDateTo(e.target.value)}
              className="rounded-[var(--r-sm)] px-2 py-1.5 text-sm border focus:outline-none focus:border-[var(--accent-light)]"
              style={{ background: "var(--ct-surface)", color: "var(--ct-text-primary)", borderColor: "var(--ct-border-default)" }}
            />
          </div>
          <button
            onClick={loadRecords}
            disabled={loading}
            className="px-4 py-1.5 text-sm font-medium rounded-[var(--r-md)] disabled:opacity-50 transition-colors"
            style={{ background: "var(--accent-light)", color: "var(--accent-light-on-solid)" }}
          >
            {loading ? "Loading…" : "Load Records"}
          </button>
        </div>

        {/* Status messages */}
        {error && (
          <div className="text-sm px-4 py-2 rounded-[var(--r-md)]" style={{ background: "var(--danger-light-tint)", color: "var(--danger-light)" }}>
            {error}
          </div>
        )}
        {successMsg && (
          <div className="text-sm px-4 py-2 rounded-[var(--r-md)]" style={{ background: "var(--success-light-tint)", color: "var(--success-light)" }}>
            {successMsg}
          </div>
        )}
        <IssueList title={`${skipped.length} not enrolled`} items={skipped} tone="amber" />
        <IssueList title="Please note" items={notes} tone="info" />

        {/* Results */}
        {loaded && (
          <>
            {/* Broker filter */}
            <div className="flex items-center gap-3">
              <span className="text-sm" style={{ color: "var(--ct-text-secondary)" }}>
                <span className="font-semibold" style={{ color: "var(--ct-text-primary)" }}>{records.length}</span> record
                {records.length !== 1 ? "s" : ""} pending enrollment
              </span>
              {records.length > 0 && (
                <select
                  value={brokerFilter}
                  onChange={(e) => { setBrokerFilter(e.target.value); setSelectedErcot(new Set()); setSelectedInternal(new Set()); }}
                  className="rounded-[var(--r-sm)] px-2 py-1 text-sm border focus:outline-none focus:border-[var(--accent-light)]"
                  style={{ background: "var(--ct-surface)", color: "var(--ct-text-primary)", borderColor: "var(--ct-border-default)" }}
                >
                  <option value="">All brokers ({records.length})</option>
                  {brokers.map(([code, name]) => (
                    <option key={code} value={code}>
                      {code} — {name} ({records.filter((r) => r.broker_code === code).length})
                    </option>
                  ))}
                </select>
              )}
            </div>

            {/* ── ERCOT Submissions ─────────────────────────────────── */}
            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <div>
                  <h2 className="text-sm font-semibold uppercase tracking-wide" style={{ color: "var(--ct-text-primary)" }}>
                    ERCOT Submissions
                  </h2>
                  <p className="text-xs" style={{ color: "var(--ct-text-muted)" }}>New enrollments · Additions</p>
                </div>
                {ercotSelectedCount > 0 && (
                  <button
                    onClick={generateMassRoll}
                    disabled={generating}
                    className="px-4 py-1.5 text-sm font-medium rounded-[var(--r-md)] disabled:opacity-50 transition-colors"
                    style={{ background: "var(--accent-light)", color: "var(--accent-light-on-solid)" }}
                  >
                    {generating ? "Generating…" : `Generate MassRoll (${ercotSelectedCount})`}
                  </button>
                )}
              </div>
              {ercotVisible.length === 0 ? (
                <p className="text-sm py-3" style={{ color: "var(--ct-text-muted)" }}>No pending records.</p>
              ) : (
                <RecordTable
                  records={ercotVisible}
                  selected={selectedErcot}
                  onToggleRow={toggleErcotRow}
                  onToggleAll={toggleAllErcot}
                  selectAllRef={selectAllErcotRef}
                  onStartSaved={loadRecords}
                />
              )}
            </div>

            {/* ── Internal Processing ───────────────────────────────── */}
            <div className="space-y-2 pt-4 border-t" style={{ borderColor: "var(--ct-border-default)" }}>
              <div className="flex items-center justify-between">
                <div>
                  <h2 className="text-sm font-semibold uppercase tracking-wide" style={{ color: "var(--ct-text-primary)" }}>
                    Internal Processing
                  </h2>
                  <p className="text-xs" style={{ color: "var(--ct-text-muted)" }}>Renewals · Assignments · Blend &amp; Extend</p>
                </div>
                {internalSelectedCount > 0 && (
                  <button
                    onClick={createInternalBatch}
                    disabled={creatingInternal}
                    className="px-4 py-1.5 text-sm font-medium rounded-[var(--r-md)] disabled:opacity-50 transition-colors"
                    style={{ background: "var(--accent-light)", color: "var(--accent-light-on-solid)" }}
                  >
                    {creatingInternal ? "Creating…" : `Create Internal Batch (${internalSelectedCount})`}
                  </button>
                )}
              </div>
              {internalVisible.length === 0 ? (
                <p className="text-sm py-3" style={{ color: "var(--ct-text-muted)" }}>No pending records.</p>
              ) : (
                <RecordTable
                  records={internalVisible}
                  selected={selectedInternal}
                  onToggleRow={toggleInternalRow}
                  onToggleAll={toggleAllInternal}
                  selectAllRef={selectAllInternalRef}
                  onStartSaved={loadRecords}
                />
              )}
            </div>

            {/* ── Held for a later start ────────────────────────────── */}
            {held.length > 0 && (
              <div className="space-y-2 pt-4 border-t" style={{ borderColor: "var(--ct-border-default)" }}>
                <h2 className="text-sm font-semibold uppercase tracking-wide" style={{ color: "var(--ct-text-primary)" }}>
                  Held for a later start ({held.length})
                </h2>
                <p className="text-xs" style={{ color: "var(--ct-text-muted)" }}>
                  Start more than 30 days away. Each one can be sent from the date shown: load a date range that includes its start and it is in the lists above.
                </p>
                <div className="overflow-x-auto rounded-[var(--r-lg)] border" style={{ borderColor: "var(--ct-border-default)" }}>
                  <table className="min-w-full text-xs" style={{ color: "var(--ct-text-secondary)" }}>
                    <thead className="border-b" style={{ background: "var(--ct-surface-hover)", borderColor: "var(--ct-border-default)" }}>
                      <tr>{["ESI ID", "Customer", "Start Date", "Ready to send"].map((h) => <th key={h} className={TH} style={thStyle}>{h}</th>)}</tr>
                    </thead>
                    <tbody style={{ background: "var(--ct-surface)" }}>
                      {held.map((h) => (
                        <tr key={`${h.sid}-${h.esiid}`} className="border-b" style={{ borderColor: "var(--ct-border-subtle)" }}>
                          <td className="px-3 py-2 font-mono whitespace-nowrap">{h.esiid}</td>
                          <td className="px-3 py-2">{h.customer_name}</td>
                          <td className="px-3 py-2 whitespace-nowrap"><StartDate rec={h} label={h.start_date} onSaved={loadRecords} /></td>
                          <td className="px-3 py-2 whitespace-nowrap">{h.sends_on}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}
          </>
        )}
      </div>
    </Layout>
  );
}

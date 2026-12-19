import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import PastDueLayout from "../../components/PastDueLayout";
import api from "../../utils/api";
import { apiErrorMessage } from "../../utils/apiError";
import { ErrorBox, Loading, Panel, Stats, Table, label, money } from "../../components/ReportBits";
import TestCall from "../../components/TestCall";
import { CallScript, DraftEditor, LettersInfo, OutboxItem, TemplateInfo } from "../../components/LetterBits";

// The agent's work queue: one next step per open account, decided by the
// playbook (step 1). "Run the day" drafts the letters that are due and releases
// the Automatic ones (step 3); the rows say why each one still needs a person.
// Nothing here sends email or dials a phone: letters go to the local outbox, and
// the agent's calls are browser test calls on demo accounts.

interface QueueRow {
  account_id: number;
  customer_name: string;
  account_number: string;
  track: string;
  segment: string | null;
  autopay: boolean | null;
  autopay_method: string | null;
  total_due: number;
  days_late: number | null;
  broker_name: string | null;
  step_key: string;
  step_label: string;
  channel: string;
  recipient: string;
  due_on: string | null;
  priority_score: number;
  red_flag: boolean;
  required: boolean;
  reasons: string[];
  holds: string[];
  state_code: string;
  bucket: "today" | "upcoming" | "waiting";
  dnp_date: string | null; // active accounts: a promise has to be before this day
  need: Need | null; // today's rows: why a person is needed
  need_text: string | null;
  draft_id: number | null; // the step's letter, waiting for review
}
type Need = "REVIEW" | "CALL" | "DNP" | "MANAGER" | "LETTER" | "CONTACT";
interface Run {
  id: number;
  run_date: string;
  run_trigger: "MANUAL" | "SCHEDULED";
  started_by: string;
  status: "RUNNING" | "DONE" | "FAILED";
  started_at: string;
  finished_at: string | null;
  error: string | null;
  summary: {
    decided: number;
    drafted: number;
    refreshed: number;
    released: number;
    skipped: number;
    letters_off: string | null;
    errors: { account_id: number; account_number: string | null; message: string }[];
  } | null;
}
interface Queue {
  today: string;
  last_run: string | null;
  needs_run: boolean;
  data_as_of: string | null;
  stale: boolean;
  counts: { today: number; upcoming: number; waiting: number };
  red_flags: number;
  rows: QueueRow[];
}
interface PlaybookStep {
  key: string;
  label: string;
  channel: string;
  recipient: string;
  min_days_late: number;
  gap_days: number;
  required: boolean;
  why: string;
}
interface Profile {
  code: string;
  name: string;
  regulator: string;
  dnp_notice_days: number;
  min_days_late_for_dnp: number;
  dnp_min_balance: number;
  contact_hours: string;
  dnp_checklist: string[];
  citations: string[];
  verified: boolean;
}
interface Playbook {
  version: string;
  active: PlaybookStep[];
  inactive: PlaybookStep[];
  red_flags: string[];
  profiles: Profile[];
}

type Outcome = "DONE" | "NO_ANSWER" | "PROMISED" | "SKIPPED" | "CONTACT" | "DNP";

const inputCls = "rounded-[var(--r-md)] border px-2 py-1 text-xs";
const inputStyle = {
  borderColor: "var(--ct-border-default)",
  background: "var(--ct-surface)",
  color: "var(--ct-text-primary)",
};
const btnStyle = { borderColor: "var(--ct-border-default)", color: "var(--ct-text-secondary)" };

const TO: Record<string, string> = {
  CUSTOMER: "Customer",
  BROKER: "Broker",
  OPERATIONS: "Operations",
  MANAGER: "Manager",
  NONE: "—",
};
const HOW: Record<string, string> = { EMAIL: "Email", CALL: "Call", LETTER: "Letter", HANDOFF: "Hand off", NONE: "" };

const METHOD: Record<string, string> = { ACH: "ACH", CARD: "card" };
function autopayText(r: QueueRow) {
  const m = r.autopay_method;
  if (!m) return "";
  if (m === "NONE") return " · no autopay";
  if (m.startsWith("UNKNOWN:")) return ` · autopay code ${m.slice(8)}?`;
  return ` · autopay (${METHOD[m] ?? m})`;
}

// A customer can promise to pay at any step, also after the DNP notice.
function outcomesFor(r: QueueRow): { key: Outcome; text: string }[] {
  const out = stepOutcomes(r);
  if (!r.step_key.startsWith("HOLD")) out.push({ key: "PROMISED", text: "Promise to pay" });
  return out;
}

function stepOutcomes(r: QueueRow): { key: Outcome; text: string }[] {
  if (r.step_key === "FIND_CONTACT") return [{ key: "CONTACT", text: "Add contact" }];
  if (r.step_key === "A5_DNP_REVIEW") return [{ key: "DNP", text: "Send to DNP review" }];
  if (r.step_key === "A6_DISCONNECT_REVIEW") return [];
  if (r.channel === "NONE") return [];
  const out: { key: Outcome; text: string }[] = [];
  if (r.channel === "CALL") {
    out.push({ key: "DONE", text: "Talked" }, { key: "NO_ANSWER", text: "No answer" });
  } else if (r.channel === "EMAIL") {
    out.push({ key: "DONE", text: "Sent outside" });
  } else {
    out.push({ key: "DONE", text: "Done" });
  }
  if (!r.required) out.push({ key: "SKIPPED", text: "Skip" });
  return out;
}

const day = (iso: string) =>
  new Date(`${iso}T00:00`).toLocaleDateString("en-US", { month: "short", day: "numeric" });

function StepForm({
  row,
  today,
  outcome,
  onDone,
  onCancel,
}: {
  row: QueueRow;
  today: string;
  outcome: Outcome;
  onDone: () => void;
  onCancel: () => void;
}) {
  const [note, setNote] = useState("");
  const [promise, setPromise] = useState("");
  const [route, setRoute] = useState<"PLAN" | "APPROVAL">("PLAN");
  const [payNow, setPayNow] = useState("");
  const [email, setEmail] = useState("");
  const [phone, setPhone] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const title: Record<Outcome, string> = {
    DONE: row.channel === "EMAIL" ? "Sent outside this app" : row.channel === "CALL" ? "Talked to the customer" : "Mark done",
    NO_ANSWER: "No answer",
    PROMISED: "Promised to pay",
    SKIPPED: "Skip this step",
    CONTACT: "Contact found",
    DNP: "Send to DNP review (approval queue)",
  };

  // same rule as promise_is_late() in the playbook; the server decides
  const late = outcome === "PROMISED" && !!promise && !!row.dnp_date && promise > today && promise >= row.dnp_date;
  const noteRequired = outcome === "SKIPPED" || outcome === "DNP" || (late && route === "APPROVAL");

  const submit = async () => {
    setErr(null);
    if (outcome === "SKIPPED" && !note.trim()) return setErr("Say why the step is skipped.");
    if (outcome === "PROMISED" && !promise) return setErr("Pick the date the customer promised.");
    if (late && route === "PLAN" && !(Number(payNow) > 0)) return setErr("Enter the payment to collect now.");
    if (late && route === "APPROVAL" && !note.trim()) return setErr("Tell the manager why the later date is needed.");
    if (outcome === "CONTACT" && !email.trim() && !phone.trim()) return setErr("Enter an email or a phone.");
    if (outcome === "DNP" && !note.trim()) return setErr("Give the reason for Operations.");
    setBusy(true);
    try {
      if (outcome === "DNP") {
        await api.post(`/collections/accounts/${row.account_id}/dnp-notice`, { reason: note.trim() });
        await api.post(`/collections/agent/accounts/${row.account_id}/redecide`);
      } else if (outcome === "PROMISED") {
        await api.post(`/collections/agent/accounts/${row.account_id}/promise`, {
          promise_date: promise,
          route: late ? route : null,
          pay_now: late && route === "PLAN" ? Number(payNow) : null,
          note: note.trim() || null,
        });
      } else {
        await api.post(`/collections/agent/accounts/${row.account_id}/complete`, {
          step_key: row.step_key,
          outcome: outcome === "CONTACT" ? "DONE" : outcome,
          note: note.trim() || null,
          contact_email: outcome === "CONTACT" ? email.trim() || null : null,
          contact_phone: outcome === "CONTACT" ? phone.trim() || null : null,
        });
      }
      onDone();
    } catch (e) {
      setErr(apiErrorMessage(e, "Could not save"));
      setBusy(false);
    }
  };

  return (
    <div className="flex flex-wrap items-center gap-2 py-2">
      <span className="text-xs font-medium" style={{ color: "var(--ct-text-secondary)" }}>
        {title[outcome]}:
      </span>
      {outcome === "PROMISED" && (
        <input type="date" value={promise} min={today} onChange={(e) => setPromise(e.target.value)} className={inputCls} style={inputStyle} aria-label="Promised date" />
      )}
      {outcome === "PROMISED" && !promise && (
        <span className="text-xs" style={{ color: "var(--ct-text-muted)" }}>
          {row.track !== "ACTIVE" || !row.dnp_date
            ? "Any date is fine."
            : row.dnp_date <= today
              ? "The DNP date is here: any day after today needs a payment plan or approval."
              : `Before the DNP date, ${day(row.dnp_date)}. Later needs a payment plan or approval.`}
        </span>
      )}
      {late && row.dnp_date && (
        <div className="w-full flex flex-wrap items-center gap-x-4 gap-y-1 text-xs" style={{ color: "var(--ct-text-primary)" }}>
          <span className="w-full" style={{ color: "var(--amber-light)" }}>
            {day(promise)} is {row.dnp_date <= today ? "past the DNP date" : `not before the DNP date (${day(row.dnp_date)})`}. Get a payment now:
          </span>
          <label className="flex items-center gap-1.5">
            <input type="radio" checked={route === "PLAN"} onChange={() => setRoute("PLAN")} />
            Payment plan
          </label>
          {route === "PLAN" && (
            <span className="flex items-center gap-1.5">
              $
              <input type="number" min="0.01" step="0.01" value={payNow} onChange={(e) => setPayNow(e.target.value)} placeholder="Pay now" className={`${inputCls} w-24`} style={inputStyle} aria-label="Payment to collect now" />
              {Number(payNow) > 0 && Number(payNow) < row.total_due
                ? `now, ${money(row.total_due - Number(payNow), 2)} by ${day(promise)}`
                : `of ${money(row.total_due, 2)}`}
            </span>
          )}
          <label className="flex items-center gap-1.5">
            <input type="radio" checked={route === "APPROVAL"} onChange={() => setRoute("APPROVAL")} />
            Ask a manager to approve the date
          </label>
        </div>
      )}
      {outcome === "CONTACT" && (
        <>
          <input value={email} onChange={(e) => setEmail(e.target.value)} placeholder="Email" className={`${inputCls} w-48`} style={inputStyle} />
          <input value={phone} onChange={(e) => setPhone(e.target.value)} placeholder="Phone" className={`${inputCls} w-36`} style={inputStyle} />
        </>
      )}
      <input
        value={note}
        onChange={(e) => setNote(e.target.value)}
        placeholder={noteRequired ? "Reason (required)" : "Note (optional)"}
        className={`${inputCls} flex-1 min-w-[12rem]`}
        style={inputStyle}
      />
      <button
        onClick={submit}
        disabled={busy}
        className="px-3 py-1 rounded-[var(--r-md)] text-xs font-medium disabled:opacity-50"
        style={{ background: "var(--ct-text-primary)", color: "var(--ct-surface)" }}
      >
        {busy ? "Saving…" : "Confirm"}
      </button>
      <button onClick={onCancel} className="px-2 py-1 text-xs" style={{ color: "var(--ct-text-muted)" }}>
        Cancel
      </button>
      {err && <span className="w-full text-xs" style={{ color: "var(--danger-light)" }}>{err}</span>}
    </div>
  );
}

type LetterPanel =
  | { id: number; kind: "draft"; outboxId: number }
  | { id: number; kind: "script"; key?: string }
  | { id: number; kind: "call" }
  | { id: number; kind: "error"; msg: string };

function stepTemplate(letters: LettersInfo | null, r: QueueRow): TemplateInfo | null {
  if (!letters) return null;
  if (r.step_key === "I5_DEMAND") return letters.templates.find((t) => t.key === "DEMAND_LETTER") ?? null;
  return letters.templates.find((t) => t.steps.includes(r.step_key)) ?? null;
}

function StepList({ title, steps }: { title: string; steps: PlaybookStep[] }) {
  return (
    <div>
      <p className="text-xs font-medium mb-1" style={{ color: "var(--ct-text-secondary)" }}>{title}</p>
      <ol className="text-xs space-y-1 list-decimal pl-4" style={{ color: "var(--ct-text-primary)" }}>
        {steps.map((s) => (
          <li key={s.key}>
            <b>{s.label}</b>{" "}
            <span style={{ color: "var(--ct-text-muted)" }}>
              ({HOW[s.channel]} → {TO[s.recipient]}; from day {s.min_days_late}
              {s.gap_days ? `, ${s.gap_days}+ days after the previous step` : ""}
              {s.required ? "" : "; can be skipped"}) — {s.why}
            </span>
          </li>
        ))}
      </ol>
    </div>
  );
}

function HowItDecides({ pb }: { pb: Playbook }) {
  return (
    <div className="grid gap-4 md:grid-cols-2">
      <StepList title="Active accounts" steps={pb.active} />
      <StepList title="Inactive accounts (moved out / final bill)" steps={pb.inactive} />
      <div>
        <p className="text-xs font-medium mb-1" style={{ color: "var(--ct-text-secondary)" }}>Red flags (go to the top)</p>
        <ul className="text-xs list-disc pl-4 space-y-1" style={{ color: "var(--ct-text-primary)" }}>
          {pb.red_flags.map((f) => <li key={f}>{f}</li>)}
        </ul>
        <p className="text-xs mt-3" style={{ color: "var(--ct-text-muted)" }}>
          Steps always run in order — a very late account still starts with the reminder. Legal holds,
          payment plans and pending approvals pause the account. Billing disputes belong to Operations.
        </p>
        <p className="text-xs mt-2" style={{ color: "var(--ct-text-muted)" }}>
          Run the day drafts the letters that are due and releases the ones set to Automatic on the Letters page.
          A call or broker notice nobody did is skipped when the next step is due. It never dials a phone, starts a
          DNP or releases a letter a manager signs. Released letters go to the outbox here; nothing is emailed.
        </p>
        <p className="text-xs font-medium mt-3 mb-1" style={{ color: "var(--ct-text-secondary)" }}>Promise to pay</p>
        <ul className="text-xs list-disc pl-4 space-y-1" style={{ color: "var(--ct-text-primary)" }}>
          <li><b>Active:</b> the date must be before the DNP date. The steps continue and the DNP does not move.</li>
          <li><b>Active, on or after the DNP date:</b> offer a payment plan with a payment now, or ask a manager. The DNP waits only once that payment is in, or the manager approves.</li>
          <li><b>Inactive:</b> any date, no approval. The steps continue.</li>
        </ul>
      </div>
      {pb.profiles.map((p) => (
        <div key={p.code}>
          <p className="text-xs font-medium mb-1" style={{ color: "var(--ct-text-secondary)" }}>
            {p.name} rules ({p.regulator}){" "}
            {!p.verified && (
              <span className="ml-1 px-1.5 py-0.5 rounded text-[10px]" style={{ background: "var(--amber-light-tint, transparent)", color: "var(--amber-light)" }}>
                needs compliance sign-off
              </span>
            )}
          </p>
          <p className="text-xs" style={{ color: "var(--ct-text-primary)" }}>
            DNP review from day {p.min_days_late_for_dnp}, {p.dnp_notice_days}-day notice, balance at least {money(p.dnp_min_balance)}. Contact hours: {p.contact_hours}.
          </p>
          <p className="text-xs mt-1" style={{ color: "var(--ct-text-muted)" }}>Before a disconnect, Operations checks:</p>
          <ul className="text-xs list-disc pl-4" style={{ color: "var(--ct-text-primary)" }}>
            {p.dnp_checklist.map((c) => <li key={c}>{c}</li>)}
          </ul>
          <p className="text-[11px] mt-1" style={{ color: "var(--ct-text-muted)" }}>{p.citations.join(" · ")}</p>
        </div>
      ))}
    </div>
  );
}

function LastRun({ run }: { run: Run }) {
  const s = run.summary;
  const n = (count: number, one: string, many = `${one}s`) => `${count} ${count === 1 ? one : many}`;
  return (
    <div className="mb-4 rounded-[var(--r-lg)] border px-4 py-3 text-xs" style={{ borderColor: "var(--ct-border-default)", color: "var(--ct-text-primary)" }}>
      <p>
        <b>Last daily run</b>{" "}
        <span style={{ color: "var(--ct-text-muted)" }}>
          {new Date(run.started_at).toLocaleString()} · {run.run_trigger === "SCHEDULED" ? "on schedule" : `by ${run.started_by}`}
        </span>
      </p>
      {run.status === "RUNNING" && <p className="mt-1">Running now. Refresh in a minute.</p>}
      {run.status === "FAILED" && (
        <p className="mt-1" style={{ color: "var(--danger-light)" }}>It did not finish: {run.error}. Run the day again.</p>
      )}
      {run.status === "DONE" && s && (
        <p className="mt-1">
          {n(s.decided, "account")} checked · {n(s.drafted, "letter")} drafted · {s.released} released automatically
          {s.refreshed > 0 && ` · ${n(s.refreshed, "waiting draft")} updated`}
          {s.skipped > 0 && ` · ${n(s.skipped, "optional step")} skipped, not done in time`}
        </p>
      )}
      {s?.letters_off && <p className="mt-1" style={{ color: "var(--amber-light)" }}>{s.letters_off}</p>}
      {!!s?.errors.length && (
        <div className="mt-1" style={{ color: "var(--danger-light)" }}>
          {n(s.errors.length, "account")} could not be worked:
          <ul className="list-disc pl-4">
            {s.errors.slice(0, 10).map((e) => (
              <li key={e.account_id}>
                <Link href={`/past-due/${e.account_id}`} className="underline">{e.account_number ?? e.account_id}</Link>: {e.message}
              </li>
            ))}
          </ul>
          {s.errors.length > 10 && <p>and {s.errors.length - 10} more</p>}
        </div>
      )}
    </div>
  );
}

const NEED_TEXT: Record<Need, string> = {
  REVIEW: "Drafts to review",
  CALL: "Calls",
  DNP: "DNP / disconnect",
  MANAGER: "Manager",
  LETTER: "Letters not drafted",
  CONTACT: "Contact missing",
};
const NEEDS = Object.keys(NEED_TEXT) as Need[];

const FILTERS = ["all", "red", "ACTIVE", "INACTIVE"] as const;
type Filter = (typeof FILTERS)[number];
const FILTER_TEXT: Record<Filter, string> = {
  all: "All",
  red: "Red flags",
  ACTIVE: "Active",
  INACTIVE: "Inactive",
};
const PAGE = 50;

export default function TodayPage() {
  const [q, setQ] = useState<Queue | null>(null);
  const [pb, setPb] = useState<Playbook | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const [lastRun, setLastRun] = useState<Run | null>(null);
  const [need, setNeed] = useState<Need | null>(null);
  const [bucket, setBucket] = useState<QueueRow["bucket"]>("today");
  const [filter, setFilter] = useState<Filter>("all");
  const [find, setFind] = useState("");
  const [shown, setShown] = useState(PAGE);
  const [open, setOpen] = useState<{ id: number; outcome: Outcome } | null>(null);
  const [showRules, setShowRules] = useState(false);
  const [letters, setLetters] = useState<LettersInfo | null>(null);
  const [panel, setPanel] = useState<LetterPanel | null>(null);
  const autoRan = useRef(false);
  const callEnded = useRef(false);
  const onCallEnded = useCallback(() => { callEnded.current = true; }, []);
  // the list reloads when the panel closes: the result stays readable until then
  const closePanel = () => {
    setPanel(null);
    if (callEnded.current) load();
    callEnded.current = false;
  };

  const load = useCallback(() => {
    api.get("/collections/agent/runs", { params: { limit: 1 } }).then((r) => setLastRun(r.data[0] ?? null)).catch(() => {});
    return api
      .get("/collections/agent/queue")
      .then((r) => setQ(r.data))
      .catch((e) => setError(apiErrorMessage(e, "Failed to load the queue")));
  }, []);

  // "run" only decides the next steps; "daily" also writes the letters
  const run = useCallback(async (what: "run" | "daily") => {
    setRunning(true);
    setError(null);
    setPanel(null);
    try {
      await api.post(`/collections/agent/${what}`);
      await load();
    } catch (e) {
      setError(apiErrorMessage(e, "The run failed"));
    } finally {
      setRunning(false);
    }
  }, [load]);

  useEffect(() => {
    load();
    api.get("/collections/agent/playbook").then((r) => setPb(r.data)).catch(() => {});
    api.get("/collections/agent/letters").then((r) => setLetters(r.data)).catch(() => {});
  }, [load]);

  // decide once a day / after a new AR import, without a click
  useEffect(() => {
    if (q?.needs_run && !autoRan.current) {
      autoRan.current = true;
      run("run");
    }
  }, [q, run]);

  const rows = useMemo(() => {
    if (!q) return [];
    const want = find.trim().toLowerCase();
    return q.rows.filter((r) => {
      if (r.bucket !== bucket) return false;
      if (bucket === "today" && need && r.need !== need) return false;
      if (want && !`${r.customer_name ?? ""} ${r.account_number ?? ""}`.toLowerCase().includes(want)) return false;
      if (filter === "red") return r.red_flag;
      if (filter === "ACTIVE" || filter === "INACTIVE") return r.track === filter;
      return true;
    });
  }, [q, bucket, need, filter, find]);

  const situations = letters?.templates.filter((t) => t.situation && t.channel !== "CALL") ?? [];

  const draft = async (r: QueueRow, templateKey?: string) => {
    setOpen(null);
    try {
      const res = await api.post(`/collections/agent/accounts/${r.account_id}/draft`, { template_key: templateKey ?? null });
      const item: OutboxItem = res.data;
      setPanel({ id: r.account_id, kind: "draft", outboxId: item.id });
      if (item.status !== "NEEDS_REVIEW") load(); // released automatically
    } catch (e: unknown) {
      const status = (e as { response?: { status?: number } })?.response?.status;
      if (status === 409) {
        // a draft of this letter is already waiting: open it
        const list = await api.get("/collections/agent/outbox", { params: { account_id: r.account_id, status: "NEEDS_REVIEW" } });
        const want = templateKey ?? stepTemplate(letters, r)?.key;
        const hit = (list.data.rows as OutboxItem[]).find((x) => !want || x.template_key.startsWith(want)) ?? list.data.rows[0];
        if (hit) return setPanel({ id: r.account_id, kind: "draft", outboxId: hit.id });
      }
      setPanel({ id: r.account_id, kind: "error", msg: apiErrorMessage(e, "Could not draft the letter") });
    }
  };

  const todayRows = q?.rows.filter((r) => r.bucket === "today") ?? [];

  return (
    <PastDueLayout title="Today">
      {error && <ErrorBox msg={error} />}
      {!q && !error && <Loading />}
      {q && (
        <>
          <div className="flex flex-wrap items-center gap-3 mb-4 text-xs" style={{ color: "var(--ct-text-muted)" }}>
            <span>
              Decided {q.last_run ? new Date(q.last_run).toLocaleString() : "never"} · AR data as of{" "}
              {q.data_as_of ?? "—"}
            </span>
            <button
              onClick={() => run("daily")}
              disabled={running}
              data-tour="run-day"
              className="px-3 py-1 rounded-[var(--r-md)] font-medium disabled:opacity-50"
              style={{ background: "var(--ct-text-primary)", color: "var(--ct-surface)" }}
            >
              {running ? "Working…" : "Run the day"}
            </button>
            <button data-tour="how-it-decides" onClick={() => setShowRules((s) => !s)} className="px-2 py-0.5 rounded-[var(--r-md)] border" style={btnStyle}>
              {showRules ? "Hide" : "How it decides"}
            </button>
          </div>

          {q.stale && (
            <div className="mb-4 rounded-[var(--r-lg)] border px-4 py-3 text-xs" style={{ borderColor: "var(--ct-border-default)", color: "var(--amber-light)" }}>
              The latest AR sheet is from {q.data_as_of ?? "never"}. Days late are frozen at that sheet; import this
              week&apos;s AR sheet (and billing / payment sheets) so the queue reflects today.
            </div>
          )}

          {lastRun && <LastRun run={lastRun} />}

          {showRules && pb && (
            <Panel title={`How the playbook decides (version ${pb.version})`}>
              <HowItDecides pb={pb} />
            </Panel>
          )}

          <Stats
            tour="today-stats"
            items={[
              { label: "To do today", value: q.counts.today },
              { label: "Red flags today", value: q.red_flags, tone: q.red_flags ? "var(--danger-light)" : "var(--ct-text-muted)" },
              { label: "Owed on today's list", value: money(todayRows.reduce((a, r) => a + r.total_due, 0)) },
              { label: "Need a contact first", value: todayRows.filter((r) => r.need === "CONTACT").length },
            ]}
          />

          <Panel
            title="Next step for each account"
            tour="today-steps"
            note="Red flags first, then by balance and days late. Do the step outside this page, then record it here — the next step is decided right away."
          >
            <div data-tour="today-filters" className="flex flex-wrap gap-2 mb-3">
              {(["today", "upcoming", "waiting"] as const).map((b) => (
                <button
                  key={b}
                  onClick={() => { setBucket(b); setShown(PAGE); }}
                  className="px-3 py-1 rounded-[var(--r-md)] border text-xs font-medium"
                  style={bucket === b ? { background: "var(--ct-text-primary)", color: "var(--ct-surface)", borderColor: "var(--ct-text-primary)" } : btnStyle}
                >
                  {label(b)} ({q.counts[b]})
                </button>
              ))}
              <span className="w-px mx-1" style={{ background: "var(--ct-border-default)" }} />
              {FILTERS.map((f) => (
                <button
                  key={f}
                  onClick={() => { setFilter(f); setShown(PAGE); }}
                  className="px-2 py-1 rounded-[var(--r-md)] border text-xs"
                  style={filter === f ? { borderColor: "var(--ct-text-primary)", color: "var(--ct-text-primary)" } : btnStyle}
                >
                  {FILTER_TEXT[f]}
                </button>
              ))}
              <input
                type="search"
                value={find}
                onChange={(e) => { setFind(e.target.value); setShown(PAGE); }}
                placeholder="Customer or account"
                aria-label="Find a customer or account"
                className={`${inputCls} w-48`}
                style={inputStyle}
              />
            </div>

            {bucket === "today" && (
              <div data-tour="today-needs" className="flex flex-wrap items-center gap-2 mb-3 text-xs">
                <span style={{ color: "var(--ct-text-muted)" }}>Needs a person for:</span>
                {NEEDS.map((k) => {
                  const count = todayRows.filter((r) => r.need === k).length;
                  if (!count && need !== k) return null;
                  return (
                    <button
                      key={k}
                      onClick={() => { setNeed(need === k ? null : k); setShown(PAGE); }}
                      aria-pressed={need === k}
                      className="px-2 py-1 rounded-[var(--r-md)] border"
                      style={need === k ? { borderColor: "var(--ct-text-primary)", color: "var(--ct-text-primary)" } : btnStyle}
                    >
                      {NEED_TEXT[k]} ({count})
                    </button>
                  );
                })}
              </div>
            )}

            <Table<QueueRow>
              empty={bucket === "today" ? "Nothing to do today." : "Nothing here."}
              rows={rows.slice(0, shown)}
              rowKey={(r) => r.account_id}
              expand={(r) =>
                panel?.id === r.account_id ? (
                  <div className="max-w-3xl">
                    {panel.kind === "draft" && (
                      <DraftEditor
                        id={panel.outboxId}
                        isManager={!!letters?.is_manager}
                        onChanged={(it) => { if (it.status !== "NEEDS_REVIEW") load(); }}
                      />
                    )}
                    {panel.kind === "script" && <CallScript accountId={r.account_id} templateKey={panel.key} />}
                    {panel.kind === "error" && <p style={{ color: "var(--danger-light)" }}>{panel.msg}</p>}
                    {panel.kind === "call" && (
                      <TestCall
                        accountId={r.account_id}
                        practiceOnly={stepTemplate(letters, r)?.channel !== "CALL"}
                        onEnded={onCallEnded}
                      />
                    )}
                    <button onClick={closePanel} className="mt-1 text-xs" style={{ color: "var(--ct-text-muted)" }}>
                      Close
                    </button>
                  </div>
                ) : null
              }
              cols={[
                {
                  head: "Customer",
                  cell: (r) => (
                    <div className="min-w-[12rem]">
                      <div className="flex items-center gap-1.5">
                        {r.red_flag && (
                          <span className="px-1.5 py-0.5 rounded text-[10px] font-semibold" style={{ background: "var(--danger-light-tint)", color: "var(--danger-light)" }}>
                            RED
                          </span>
                        )}
                        <Link href={`/past-due/${r.account_id}`} className="font-medium hover:underline">
                          {r.customer_name || r.account_number}
                        </Link>
                      </div>
                      <p style={{ color: "var(--ct-text-muted)" }}>
                        {r.account_number} · {label(r.segment)} · {label(r.track)}
                        {autopayText(r)}
                      </p>
                    </div>
                  ),
                },
                { head: "Owed", right: true, cell: (r) => <b>{money(r.total_due, 2)}</b> },
                { head: "Days late", right: true, cell: (r) => r.days_late ?? "—" },
                {
                  head: "Next step",
                  cell: (r) => (
                    <div className="min-w-[16rem]">
                      <p className="font-medium">{r.step_label}</p>
                      <p style={{ color: "var(--ct-text-muted)" }}>
                        {[HOW[r.channel], r.recipient !== "NONE" ? `to ${TO[r.recipient] ?? r.recipient}` : "", r.due_on ? `due ${r.due_on}` : ""]
                          .filter(Boolean)
                          .join(" · ")}
                      </p>
                      {r.need_text && <p className="mt-0.5 font-medium" style={{ color: "var(--ct-text-secondary)" }}>{r.need_text}</p>}
                      <ul className="mt-1 space-y-0.5">
                        {r.reasons.map((x) => <li key={x} style={{ color: "var(--ct-text-secondary)" }}>• {x}</li>)}
                        {r.holds.map((x) => <li key={x} style={{ color: "var(--amber-light)" }}>• {x}</li>)}
                      </ul>
                      {open?.id === r.account_id && (
                        <StepForm
                          row={r}
                          today={q.today}
                          outcome={open.outcome}
                          onCancel={() => setOpen(null)}
                          onDone={() => { setOpen(null); load(); }}
                        />
                      )}
                    </div>
                  ),
                },
                {
                  head: "Record",
                  cell: (r) => (
                    <div className="flex flex-wrap gap-1 max-w-[14rem]">
                      {(() => {
                        const t = stepTemplate(letters, r);
                        if (!t || t.via_dnp_review || r.step_key.startsWith("WAIT") || r.step_key.startsWith("HOLD")) return null;
                        return t.channel === "CALL" ? (
                          <>
                          {r.account_number?.startsWith("DEMO-") && (
                            <button
                              onClick={() => { setOpen(null); setPanel({ id: r.account_id, kind: "call" }); }}
                              className="px-2 py-0.5 rounded-[var(--r-md)] text-xs font-medium whitespace-nowrap"
                              style={{ background: "var(--ct-text-primary)", color: "var(--ct-surface)" }}
                            >
                              Test call
                            </button>
                          )}
                          <button
                            onClick={() => setPanel(panel?.id === r.account_id && panel.kind === "script" ? null : { id: r.account_id, kind: "script" })}
                            className="px-2 py-0.5 rounded-[var(--r-md)] border text-xs font-medium whitespace-nowrap"
                            style={{ borderColor: "var(--ct-text-primary)", color: "var(--ct-text-primary)" }}
                          >
                            Script
                          </button>
                          </>
                        ) : (
                          <button
                            onClick={() => {
                              if (!r.draft_id) return draft(r);
                              setOpen(null);
                              setPanel({ id: r.account_id, kind: "draft", outboxId: r.draft_id });
                            }}
                            className="px-2 py-0.5 rounded-[var(--r-md)] text-xs font-medium whitespace-nowrap"
                            style={{ background: "var(--ct-text-primary)", color: "var(--ct-surface)" }}
                          >
                            {r.draft_id ? "Review" : "Draft"} {t.channel === "LETTER" ? "letter" : "email"}
                          </button>
                        );
                      })()}
                      {r.account_number?.startsWith("DEMO-") && stepTemplate(letters, r)?.channel !== "CALL" && (
                        <button
                          onClick={() => { setOpen(null); setPanel({ id: r.account_id, kind: "call" }); }}
                          className="px-2 py-0.5 rounded-[var(--r-md)] border text-xs whitespace-nowrap"
                          style={btnStyle}
                        >
                          Practice call
                        </button>
                      )}
                      {outcomesFor(r).map((o) => (
                        <button
                          key={o.key}
                          onClick={() => setOpen({ id: r.account_id, outcome: o.key })}
                          className="px-2 py-0.5 rounded-[var(--r-md)] border text-xs whitespace-nowrap"
                          style={btnStyle}
                        >
                          {o.text}
                        </button>
                      ))}
                      {situations.length > 0 && (
                        <select
                          value=""
                          onChange={(e) => e.target.value && draft(r, e.target.value)}
                          className="rounded-[var(--r-md)] border px-1 py-0.5 text-xs max-w-[9rem]"
                          style={btnStyle}
                          aria-label="Draft another letter"
                        >
                          <option value="">Other letter…</option>
                          {situations.map((t) => (
                            <option key={t.key} value={t.key}>{t.name}</option>
                          ))}
                        </select>
                      )}
                      {r.step_key === "A6_DISCONNECT_REVIEW" && (
                        <Link href={`/past-due/${r.account_id}`} className="text-xs hover:underline" style={{ color: "var(--ct-text-secondary)" }}>
                          Open account →
                        </Link>
                      )}
                    </div>
                  ),
                },
              ]}
            />
            {rows.length > shown && (
              <div className="text-center mt-3">
                <button onClick={() => setShown((s) => s + PAGE)} className="px-3 py-1 rounded-[var(--r-md)] border text-xs" style={btnStyle}>
                  Show more ({rows.length - shown} left)
                </button>
              </div>
            )}
          </Panel>
        </>
      )}
    </PastDueLayout>
  );
}

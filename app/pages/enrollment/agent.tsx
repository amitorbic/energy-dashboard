import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import Layout from "../../components/Layout";
import api from "../../utils/api";
import { apiErrorMessage } from "../../utils/apiError";
import { ErrorBox, Loading, Panel } from "../../components/ReportBits";
import { btnStyle, fieldStyle, primaryStyle } from "../../components/LetterBits";
import EnrollmentAgentNav from "../../components/EnrollmentAgentNav";

interface Item {
  key: string;
  priority: number;
  title: string;
  count: number;
  why: string;
  do: string;
  link: string;
}
interface Row {
  sid: number;
  esi_id: string;
  customer_name: string;
  type: string;
  start: string | null;
  note?: string | null;
  not_signed?: boolean;
  not_listed?: boolean;
  reason?: string | null;
  response_id?: number;
  reason_code?: string | null;
  ercot_reason?: string | null;
}
interface Queue {
  items: Item[];
  groups: Record<"ercot" | "internal" | "rejected" | "blocked" | "later", Row[]>;
}
interface Reject {
  code: string | null;
  ercot_reason: string | null;
  meaning: { rule_id: number; text: string } | null;
  times_rejected: number;
  checks: { ok: boolean; text: string; fix: "confirmation" | "start_date" | "ask" | null }[];
  pending: boolean;
  teach: string | null;
}
interface Answer {
  answer: string;
  stories: { esi_id: string; lines: string[] }[];
  confirmations: { sid: number; lines: string[] }[];
  sources: string[];
  by: string;
  note: string | null;
}
interface Email {
  id: number;
  template_key: string;
  audience: string;
  esi_id: string;
  to_address: string | null;
  subject: string;
  body: string;
}

const btn = "px-2 py-0.5 rounded-[var(--r-md)] border text-xs whitespace-nowrap disabled:opacity-50";
const muted = { color: "var(--ct-text-muted)" };
const line = { borderColor: "var(--ct-border-default)" };
const DO_NOW: Record<number, string> = { 1: "Do first", 2: "Today", 3: "Check" };
// Skipped ESI IDs, each with the engine's reason.
const skippedText = (list?: { esi_id?: string; esiid?: string; reason: string }[]) =>
  (list ?? []).map((x) => `${x.esi_id || x.esiid || "No ESI ID"}: ${x.reason}`).join("; ");
const FIX: Record<string, string> = {
  confirmation: "Correct it on the contract confirmation",
  start_date: "Change the start date on Pending Enrollment",
  ask: "Ask the customer or the utility",
};

function List({ rows, last, cell }: { rows: Row[]; last: string; cell: (r: Row) => React.ReactNode }) {
  return (
    <div className="overflow-x-auto max-h-96 overflow-y-auto">
      <table className="text-xs w-full">
        <thead>
          <tr className="text-left" style={muted}>
            {["Confirmation", "ESI ID", "Customer", "Type", "Start", last].map((h) => (
              <th key={h} className="py-1 pr-3 font-medium">{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={`${r.sid}-${r.esi_id}`} className="border-t align-top" style={line}>
              <td className="py-1.5 pr-3">{r.sid}</td>
              <td className="py-1.5 pr-3 tabular-nums">{r.esi_id || "none"}</td>
              <td className="py-1.5 pr-3">{r.customer_name}</td>
              <td className="py-1.5 pr-3">{r.type}</td>
              <td className="py-1.5 pr-3 whitespace-nowrap">{r.start || "none"}</td>
              <td className="py-1.5">{cell(r)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Batch({ rows, ercot, onDone }: { rows: Row[]; ercot: boolean; onDone: (msg: string) => void }) {
  const sids = [...new Set(rows.map((r) => r.sid))];
  // An ESI ID outside the ERCOT list starts unticked: a person checks it, then ticks it.
  const [off, setOff] = useState<Set<number>>(() => new Set(rows.filter((r) => r.not_listed).map((r) => r.sid)));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const chosen = sids.filter((s) => !off.has(s));

  const toggle = (sid: number) =>
    setOff((o) => {
      const n = new Set(o);
      if (!n.delete(sid)) n.add(sid);
      return n;
    });

  const approve = async () => {
    const what = ercot ? "a MassRoll batch for ERCOT" : "an internal batch";
    const unsigned = new Set(rows.filter((r) => r.not_signed && !off.has(r.sid)).map((r) => r.sid)).size;
    const unlisted = rows.filter((r) => r.not_listed && !off.has(r.sid)).length;
    const warn =
      (unsigned ? ` ${unsigned} of them not marked signed.` : "") +
      (unlisted ? ` ${unlisted} ESI ID(s) not in the ERCOT list.` : "");
    if (!window.confirm(`Make ${what} from ${chosen.length} confirmation(s)?${warn}`)) return;
    setBusy(true);
    setError(null);
    try {
      const { data } = await api.post(`/enrollment-engine/${ercot ? "generate-masterroll" : "create-internal-batch"}`, { record_sids: chosen });
      if (ercot && data.file) {
        const url = URL.createObjectURL(new Blob([Uint8Array.from(atob(data.file), (c) => c.charCodeAt(0))]));
        const a = document.createElement("a");
        a.href = url;
        a.download = data.filename;
        a.click();
        URL.revokeObjectURL(url);
      }
      const skipped = data.skipped?.length ? ` Skipped: ${skippedText(data.skipped)}.` : "";
      onDone(`Batch ${data.batch_no} made with ${data.inserted} enrollment(s).${skipped}${ercot ? " Send the file, then mark the batch submitted in Batch History." : ""}`);
    } catch (e) {
      const detail = (e as { response?: { data?: { detail?: { skipped?: { reason: string }[] } } } })?.response?.data?.detail;
      const why = skippedText(detail?.skipped);
      setError(why ? `The batch was not made. ${why}` : apiErrorMessage(e, "The batch was not made"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      {error && <ErrorBox msg={error} />}
      <List
        rows={rows}
        last="Include"
        cell={(r) => (
          <label className="flex items-center gap-1.5">
            <input type="checkbox" checked={!off.has(r.sid)} disabled={busy} onChange={() => toggle(r.sid)} aria-label={`Include confirmation ${r.sid}`} />
            {r.not_signed && <span style={{ color: "var(--amber-light)" }}>Not marked signed</span>}
            {r.not_listed && <span style={{ color: "var(--amber-light)" }}>Review: ESI ID not in the ERCOT list</span>}
            {r.note && <span style={muted}>{r.note}</span>}
          </label>
        )}
      />
      <button className={`${btn} mt-3`} style={primaryStyle} disabled={busy || !chosen.length} onClick={approve}>
        {busy ? "Making the batch…" : `Approve and make the batch (${chosen.length})`}
      </button>
    </>
  );
}

function RejectDetail({ row, onDraft }: { row: Row; onDraft: (template: string, esi: string) => void }) {
  const [d, setD] = useState<Reject | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api
      .get(`/enrollment-engine/agent/rejects/${row.response_id}`)
      .then((r) => setD(r.data))
      .catch((e) => setError(apiErrorMessage(e, "Could not check this reject")));
  }, [row.response_id]);
  if (error) return <ErrorBox msg={error} />;
  if (!d) return <Loading />;
  return (
    <div className="space-y-2 mt-1">
      {d.meaning ? (
        <p>{d.meaning.text} <span style={muted}>(rule #{d.meaning.rule_id})</span></p>
      ) : (
        d.teach && (
          <p style={muted}>
            I have not been taught code {d.teach}. Teach it on the <Link href="/enrollment/agent-rules" className="underline">Rulebook</Link>: {`"${d.teach} means …"`}
          </p>
        )
      )}
      {d.times_rejected > 1 && <p>This ESI ID was rejected {d.times_rejected} times.</p>}
      <ul className="space-y-0.5">
        {d.checks.map((c) => (
          <li key={c.text} style={{ color: c.ok ? "var(--ct-text-secondary)" : "var(--danger-light)" }}>
            {c.ok ? "OK: " : "Fix: "}{c.text}{c.fix && `. ${FIX[c.fix]}`}
          </li>
        ))}
      </ul>
      <div className="flex flex-wrap gap-1">
        <Link href="/enrollment" className={btn} style={btnStyle}>Fix and send again</Link>
        <button className={btn} style={btnStyle} onClick={() => onDraft("rejected", row.esi_id)}>Write the email</button>
      </div>
    </div>
  );
}

function Ask() {
  const [q, setQ] = useState("");
  const [a, setA] = useState<Answer | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const ask = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setA(null);
    try {
      setA((await api.post("/enrollment-engine/agent/ask", { question: q })).data);
    } catch (err) {
      setError(apiErrorMessage(err, "Could not answer"));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Panel title="Ask the agent" note="About one customer: give the ESI ID, customer ID, or confirmation or contract number. Or ask how enrollment works.">
      <form onSubmit={ask} className="flex gap-2 max-w-3xl">
        <input
          value={q}
          onChange={(e) => setQ(e.target.value)}
          maxLength={500}
          placeholder="Does a renewal go to ERCOT?"
          aria-label="Question"
          className="flex-1 rounded-[var(--r-md)] border px-2 py-1 text-sm"
          style={fieldStyle}
        />
        <button className={btn} style={primaryStyle} disabled={busy || q.trim().length < 3}>{busy ? "Looking…" : "Ask"}</button>
      </form>
      {error && <ErrorBox msg={error} />}
      {a && (
        <div className="mt-3 text-sm space-y-2 max-w-3xl" aria-live="polite">
          {a.note && <p className="text-xs" style={{ color: "var(--amber-light)" }}>{a.note}</p>}
          <p className="whitespace-pre-line">{a.answer}</p>
          {[
            ...a.confirmations.map((c) => ({ title: `Confirmation ${c.sid}`, lines: c.lines })),
            ...a.stories.map((s) => ({ title: s.esi_id, lines: s.lines })),
          ].map((s) => (
            <div key={s.title} className="rounded-[var(--r-md)] border p-3" style={line}>
              <p className="font-medium tabular-nums">{s.title}</p>
              <ul className="text-xs mt-1 space-y-0.5">{s.lines.map((l, i) => <li key={i}>{l}</li>)}</ul>
            </div>
          ))}
          {a.sources.length > 0 && <p className="text-xs" style={muted}>From: {a.sources.join(", ")}</p>}
        </div>
      )}
    </Panel>
  );
}

function EmailCard({ email, onChange }: { email: Email; onChange: (msg: string) => void }) {
  const [to, setTo] = useState(email.to_address ?? "");
  const [subject, setSubject] = useState(email.subject);
  const [body, setBody] = useState(email.body);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const url = `/enrollment-engine/agent/emails/${email.id}`;
  const act = async (what: "save" | "approve" | "discard") => {
    setBusy(true);
    setError(null);
    try {
      if (what !== "discard") await api.put(url, { to_address: to, subject, body });
      if (what !== "save") await api.post(`${url}/${what}`);
      onChange(what === "save" ? "Draft saved." : what === "approve" ? "Email approved. It was not sent." : "Draft discarded.");
    } catch (e) {
      setError(apiErrorMessage(e, "Could not save"));
    } finally {
      setBusy(false);
    }
  };
  const field = "w-full rounded-[var(--r-md)] border px-2 py-1";
  return (
    <div className="rounded-[var(--r-md)] border p-3 text-xs space-y-2" style={line}>
      <p style={muted}>ESI ID {email.esi_id} · to the {email.audience === "BROKER" ? "broker" : "customer"}</p>
      {error && <ErrorBox msg={error} />}
      <input value={to} onChange={(e) => setTo(e.target.value)} placeholder="Email address" aria-label="To" className={field} style={fieldStyle} />
      <input value={subject} onChange={(e) => setSubject(e.target.value)} maxLength={255} aria-label="Subject" className={field} style={fieldStyle} />
      <textarea value={body} onChange={(e) => setBody(e.target.value)} rows={9} aria-label="Text" className={field} style={fieldStyle} />
      <div className="flex gap-1">
        <button className={btn} style={primaryStyle} disabled={busy} onClick={() => act("approve")}>Approve</button>
        <button className={btn} style={btnStyle} disabled={busy} onClick={() => act("save")}>Save</button>
        <button className={btn} style={btnStyle} disabled={busy} onClick={() => act("discard")}>Discard</button>
      </div>
    </div>
  );
}

export default function EnrollmentAgentPage() {
  const [q, setQ] = useState<Queue | null>(null);
  const [emails, setEmails] = useState<Email[]>([]);
  const [templates, setTemplates] = useState<{ key: string; label: string }[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [open, setOpen] = useState<number | null>(null);
  const [template, setTemplate] = useState("rejected");
  const [esi, setEsi] = useState("");

  const load = useCallback(
    () =>
      Promise.all([api.get("/enrollment-engine/agent/queue"), api.get("/enrollment-engine/agent/emails")])
        .then(([a, b]) => {
          setQ(a.data);
          setEmails(b.data.emails);
          setTemplates(b.data.templates);
        })
        .catch((e) => setError(apiErrorMessage(e, "Could not load the agent's list"))),
    [],
  );
  useEffect(() => {
    load();
  }, [load]);

  const finished = (msg: string) => {
    setError(null);
    setDone(msg);
    load();
  };
  const draft = async (t: string, e: string) => {
    setError(null);
    setDone(null);
    try {
      const r = await api.post("/enrollment-engine/agent/emails", { template: t, esi_id: e });
      setEsi("");
      finished(r.data.existing ? "There is already a draft for this one, under Emails to check." : "Draft written, under Emails to check.");
    } catch (err) {
      setError(apiErrorMessage(err, "The email was not written"));
    }
  };

  const g = q?.groups;
  return (
    <Layout title="Enrollment Agent">
      <EnrollmentAgentNav />
      {error && <ErrorBox msg={error} />}
      {done && <p className="text-sm mb-3" role="status" style={{ color: "var(--success-light)" }}>{done}</p>}
      {!q && !error && <Loading />}
      {q && g && (
        <>
          <Panel title="Today's list" note="Most urgent first. The agent prepares; a person approves.">
            {!q.items.length && <p className="text-sm">Nothing needs a person right now.</p>}
            <ul>
              {q.items.map((i) => (
                <li key={i.key} className="border-t first:border-t-0 py-2 flex flex-wrap items-baseline gap-x-3 text-sm" style={line}>
                  <span className="text-xs w-16" style={i.priority === 1 ? { color: "var(--danger-light)" } : muted}>{DO_NOW[i.priority]}</span>
                  <span className="font-medium">{i.title}: {i.count.toLocaleString()}</span>
                  <span className="text-xs flex-1 min-w-48" style={muted}>{i.why}. {i.do}.</span>
                  <Link href={i.link} className={btn} style={btnStyle}>Open</Link>
                </li>
              ))}
            </ul>
          </Panel>

          <Ask />

          {g.rejected.length > 0 && (
            <div id="rejected">
              <Panel title={`Rejected by ERCOT (${g.rejected.length})`} note="Correct what was wrong, then send it again from Pending Enrollment.">
                <List
                  rows={g.rejected}
                  last="ERCOT's reason"
                  cell={(r) => (
                    <>
                      {[r.reason_code, r.ercot_reason].filter(Boolean).join(": ") || "No reason given"}{" "}
                      <button className={btn} style={btnStyle} aria-expanded={open === r.response_id} onClick={() => setOpen(open === r.response_id ? null : r.response_id!)}>
                        {open === r.response_id ? "Close" : "What to fix"}
                      </button>
                      {r.reason && <p style={{ color: "var(--danger-light)" }}>{r.reason}</p>}
                      {open === r.response_id && <RejectDetail row={r} onDraft={draft} />}
                    </>
                  )}
                />
              </Panel>
            </div>
          )}
          {g.ercot.length > 0 && (
            <div id="ercot">
              <Panel title={`Ready for ERCOT (${g.ercot.length})`} note="Untick a confirmation to leave it out.">
                <Batch key={g.ercot.map((r) => r.sid).join()} rows={g.ercot} ercot onDone={finished} />
              </Panel>
            </div>
          )}
          {g.internal.length > 0 && (
            <div id="internal">
              <Panel title={`Ready as an internal batch (${g.internal.length})`} note="These do not go to ERCOT. Untick a confirmation to leave it out.">
                <Batch key={g.internal.map((r) => r.sid).join()} rows={g.internal} ercot={false} onDone={finished} />
              </Panel>
            </div>
          )}
          {g.blocked.length > 0 && (
            <div id="blocked">
              <Panel title={`Cannot be enrolled yet (${g.blocked.length})`}>
                <List rows={g.blocked} last="Reason" cell={(r) => r.reason} />
              </Panel>
            </div>
          )}
          {g.later.length > 0 && (
            <Panel title={`Waiting for its day (${g.later.length})`}>
              <List rows={g.later} last="Reason" cell={(r) => r.reason} />
            </Panel>
          )}

          <div id="emails">
            <Panel title={`Emails to check (${emails.length})`} note="Approving records your yes. Nothing is sent from here yet.">
              <form
                className="flex flex-wrap gap-2 mb-3 text-xs"
                onSubmit={(e) => {
                  e.preventDefault();
                  draft(template, esi);
                }}
              >
                <select value={template} onChange={(e) => setTemplate(e.target.value)} aria-label="Kind of email" className="rounded-[var(--r-md)] border px-2 py-1" style={fieldStyle}>
                  {templates.map((t) => <option key={t.key} value={t.key}>{t.label}</option>)}
                </select>
                <input value={esi} onChange={(e) => setEsi(e.target.value)} placeholder="ESI ID" aria-label="ESI ID" className="rounded-[var(--r-md)] border px-2 py-1 w-52" style={fieldStyle} />
                <button className={btn} style={btnStyle} disabled={!esi.trim()}>Write a draft</button>
              </form>
              <div className="space-y-2 max-w-3xl">
                {emails.map((e) => <EmailCard key={e.id} email={e} onChange={finished} />)}
              </div>
            </Panel>
          </div>
        </>
      )}
    </Layout>
  );
}

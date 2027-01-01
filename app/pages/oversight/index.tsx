import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import Layout from "../../components/Layout";
import { ErrorBox, Loading, Panel } from "../../components/ReportBits";
import api from "../../utils/api";
import { apiErrorMessage } from "../../utils/apiError";

// Agent oversight, for managers. It watches every agent and changes none of
// them: what is wrong is put right by a person on the agent's own screen.
// The server decides who gets in; this page only shows what it is given.

interface Work { label: string; count: number; link: string; kind: "DO" | "FIX" | "WAIT"; more: boolean }
interface Check { key: string; label: string; kind: "WRONG" | "CHECK"; error: string | null; open: number | null; looked_at: number | null }
interface Agent {
  key: string;
  name: string;
  links: { label: string; href: string }[];
  work: Work[];
  work_error: string | null;
  run: { started_at: string | null; problem: string | null; recorded: boolean } | null;
  run_error: string | null;
  checks: Check[];
  wrong: number;
  to_check: number;
  not_read: number;
}
interface Finding { id: number; what: string; found: string; fingerprint: string; note: string | null; by: string | null; at: string | null }
interface Findings { key: string; label: string; kind: Check["kind"]; link: string; total: number; rows: Finding[] }
interface LogLine { id: number; at: string; username: string; action: string; about: string | null; ref_id: number | null; note: string | null }

const RED = "var(--danger-light)";
const AMBER = "var(--amber-light)";
const TEXT = "var(--ct-text-primary)";
const MUTED = "var(--ct-text-muted)";
const LINE = { borderColor: "var(--ct-border-default)" };
const BUTTON = "px-2 py-0.5 rounded-[var(--r-md)] border disabled:opacity-40";
const WORK_COLOR = { DO: TEXT, FIX: AMBER, WAIT: MUTED };
const ACTION: Record<string, string> = {
  OPENED: "Opened", REFUSED: "Refused", LOOKED_AT: "Marked as looked at", REOPENED: "Opened again",
};
const when = (s: string) => new Date(s).toLocaleString();

function FindingRow({ f, seen, onMark }: { f: Finding; seen: boolean; onMark: (f: Finding, note: string) => Promise<void> }) {
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  return (
    <li className="flex flex-wrap items-center gap-3 py-2 border-t text-xs" style={LINE}>
      <span className="font-medium" style={{ color: TEXT }}>{f.what}</span>
      <span className="mr-auto" style={{ color: MUTED }}>
        {f.found}
        {f.by && f.at && <> · {f.by}, {when(f.at)}: {f.note}</>}
      </span>
      <input
        value={note}
        onChange={(e) => setNote(e.target.value)}
        maxLength={500}
        aria-label={`Note for ${f.what}`}
        placeholder={seen ? "Why open it again" : "What you found"}
        className="px-2 py-0.5 rounded-[var(--r-md)] border w-56"
        style={{ ...LINE, background: "var(--ct-surface)", color: TEXT }}
      />
      <button
        className={BUTTON}
        style={LINE}
        disabled={!note.trim() || busy}
        onClick={async () => {
          setBusy(true);
          await onMark(f, note);
          setBusy(false);
        }}
      >
        {seen ? "Open again" : "Looked at"}
      </button>
    </li>
  );
}

function FindingList({ check, onChanged }: { check: string; onChanged: () => void }) {
  const [data, setData] = useState<Findings | null>(null);
  const [seen, setSeen] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const latest = useRef(0);

  const load = useCallback(async () => {
    const mine = ++latest.current;
    setData(null);
    try {
      const r = await api.get<Findings>(`/oversight/checks/${check}`, { params: { looked_at: seen } });
      if (mine === latest.current) setData(r.data);
    } catch (e) {
      if (mine === latest.current) setError(apiErrorMessage(e, "Failed to load the findings"));
    }
  }, [check, seen]);
  useEffect(() => {
    setError(null);
    load();
  }, [load]);

  const mark = async (f: Finding, note: string) => {
    setError(null);
    try {
      await api.post(`/oversight/checks/${check}/mark`, { ref_id: f.id, fingerprint: f.fingerprint, note, looked_at: !seen });
      onChanged();
    } catch (e) {
      setError(apiErrorMessage(e, "Could not save"));
    }
    await load();
  };

  return (
    <div className="mt-1 mb-3 px-3 py-2 rounded-[var(--r-md)] border" style={LINE}>
      <div className="flex flex-wrap gap-3 text-xs mb-1">
        <button onClick={() => setSeen(false)} aria-pressed={!seen} style={{ color: seen ? MUTED : TEXT }}>Open</button>
        <button onClick={() => setSeen(true)} aria-pressed={seen} style={{ color: seen ? TEXT : MUTED }}>Looked at</button>
        {data && <Link href={data.link} className="ml-auto hover:underline">Go to the agent&apos;s screen</Link>}
      </div>
      {error && <ErrorBox msg={error} />}
      {!data && !error && <Loading />}
      {data && (
        <>
          <ul>{data.rows.map((f) => <FindingRow key={f.id} f={f} seen={seen} onMark={mark} />)}</ul>
          {!data.rows.length && <p className="text-xs" style={{ color: MUTED }}>None</p>}
          {data.total > data.rows.length && (
            <p className="text-xs mt-2" style={{ color: MUTED }}>Showing the newest {data.rows.length} of {data.total}</p>
          )}
        </>
      )}
    </div>
  );
}

function RunLine({ a }: { a: Agent }) {
  if (a.run_error) return <p style={{ color: AMBER }}>Daily run: {a.run_error}</p>;
  if (!a.run) return null;
  if (!a.run.recorded) return <p style={{ color: MUTED }}>Daily run: this agent does not record its runs, so it cannot be checked here</p>;
  return (
    <p style={{ color: a.run.problem ? AMBER : MUTED }}>
      Daily run: {a.run.problem ?? "in order"}
      {a.run.started_at && ` (last started ${when(a.run.started_at)})`}
    </p>
  );
}

function AgentPanel({ a, reload }: { a: Agent; reload: () => void }) {
  const [open, setOpen] = useState<string | null>(null);
  const [all, setAll] = useState(false);
  const clear = a.checks.filter((c) => !c.error && !c.open).length;
  const shown = a.checks.filter((c) => all || c.error || c.open || c.key === open);
  return (
    <Panel title={a.name}>
      <div className="flex flex-wrap gap-3 text-xs mb-3">
        {a.links.map((l) => <Link key={l.href} href={l.href} className="hover:underline">{l.label}</Link>)}
      </div>
      <div className="grid lg:grid-cols-2 gap-6 text-xs">
        <section>
          <h3 className="font-semibold mb-1" style={{ color: TEXT }}>Mistake checks</h3>
          {shown.map((c) => (
            <div key={c.key}>
              <button
                className="flex w-full gap-3 py-1 text-left hover:underline disabled:no-underline"
                disabled={!!c.error}
                aria-expanded={open === c.key}
                onClick={() => setOpen(open === c.key ? null : c.key)}
              >
                <span className="mr-auto" style={{ color: TEXT }}>{c.label}</span>
                <span style={{ color: c.error ? AMBER : !c.open ? MUTED : c.kind === "WRONG" ? RED : AMBER }}>
                  {c.error ?? (c.open ? `${c.open} ${c.kind === "WRONG" ? "wrong" : "to check"}` : "None found")}
                </span>
              </button>
              {open === c.key && <FindingList check={c.key} onChanged={reload} />}
            </div>
          ))}
          <button className="py-1 hover:underline" style={{ color: MUTED }} onClick={() => setAll(!all)}>
            {all ? "Show only what needs attention" : `${clear} of ${a.checks.length} checks found nothing. Show all`}
          </button>
        </section>
        <section>
          <h3 className="font-semibold mb-1" style={{ color: TEXT }}>Waiting for a person</h3>
          {a.work_error && <p style={{ color: AMBER }}>{a.work_error}</p>}
          {!a.work_error && !a.work.length && <p style={{ color: MUTED }}>Nothing</p>}
          {a.work.map((w) => (
            <Link key={w.label} href={w.link} className="flex gap-3 py-1 hover:underline">
              <span className="mr-auto" style={{ color: WORK_COLOR[w.kind] }}>{w.label}</span>
              <span style={{ color: WORK_COLOR[w.kind] }}>{w.count.toLocaleString()}{w.more && "+"}</span>
            </Link>
          ))}
          <div className="mt-2"><RunLine a={a} /></div>
        </section>
      </div>
    </Panel>
  );
}

function Log() {
  const [lines, setLines] = useState<LogLine[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api.get<LogLine[]>("/oversight/log").then((r) => setLines(r.data)).catch((e) => setError(apiErrorMessage(e, "Failed to load the log")));
  }, []);
  return (
    <Panel title="Log" note="The last 100 lines">
      {error && <ErrorBox msg={error} />}
      {!lines && !error && <Loading />}
      <ul className="text-xs">
        {lines?.map((l) => (
          <li key={l.id} className="flex flex-wrap gap-3 py-1">
            <span style={{ color: MUTED }}>{when(l.at)}</span>
            <span style={{ color: TEXT }}>{l.username}</span>
            <span style={{ color: l.action === "REFUSED" ? AMBER : MUTED }}>
              {ACTION[l.action] ?? l.action}
              {l.about && `: ${l.about}`}
              {l.ref_id && `, record ${l.ref_id}`}
              {l.note && ` (${l.note})`}
            </span>
          </li>
        ))}
      </ul>
    </Panel>
  );
}

export default function Oversight() {
  const [data, setData] = useState<{ at: string; agents: Agent[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [log, setLog] = useState(false);

  const load = useCallback(() => {
    setBusy(true);
    api
      .get("/oversight")
      .then((r) => {
        setData(r.data);
        setError(null);
      })
      .catch((e) => {
        setData(null);      // never leave old figures up as if they were checked now
        setError(apiErrorMessage(e, "Failed to load the oversight"));
      })
      .finally(() => setBusy(false));
  }, []);
  useEffect(load, [load]);

  const sum = (k: "wrong" | "to_check" | "not_read") => data?.agents.reduce((n, a) => n + a[k], 0) ?? 0;
  return (
    <Layout title="Agent oversight">
      <div className="flex flex-wrap items-center gap-3 mb-4 text-xs">
        <h1 className="text-lg font-semibold mr-auto" style={{ color: TEXT }}>Agent oversight</h1>
        {data && <span style={{ color: MUTED }}>Checked {when(data.at)}</span>}
        <button onClick={() => setLog(!log)} aria-pressed={log} className={BUTTON} style={LINE}>{log ? "Hide log" : "Log"}</button>
        <button onClick={load} disabled={busy} className={BUTTON} style={LINE}>{busy ? "Checking" : "Check again"}</button>
      </div>
      {error && <ErrorBox msg={error} />}
      {!data && !error && <Loading />}
      {data && (
        <div className="space-y-4">
          <p className="text-sm">
            <span style={{ color: sum("wrong") ? RED : MUTED }}>{sum("wrong")} wrong</span>
            <span style={{ color: MUTED }}> · </span>
            <span style={{ color: sum("to_check") ? AMBER : MUTED }}>{sum("to_check")} to check</span>
            <span style={{ color: MUTED }}> · </span>
            <span style={{ color: sum("not_read") ? AMBER : MUTED }}>{sum("not_read")} could not be read</span>
          </p>
          {log && <Log />}
          {data.agents.map((a) => <AgentPanel key={a.key} a={a} reload={load} />)}
          {!data.agents.length && <p className="text-sm" style={{ color: MUTED }}>Your login has no module with an agent.</p>}
        </div>
      )}
    </Layout>
  );
}

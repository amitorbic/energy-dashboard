import { useEffect, useRef, useState } from "react";
import PastDueLayout from "../../components/PastDueLayout";
import api from "../../utils/api";
import { apiErrorMessage } from "../../utils/apiError";
import { ErrorBox, Loading, Panel } from "../../components/ReportBits";
import TeachRule from "../../components/TeachRule";
import { Transcript } from "../../components/TestCall";

// The practice bench: made-up customers the agent is tried on, by email and by call.
// Nothing is saved or sent. Misses are taught as rules, then the situation is run again.

interface Situation {
  key: string;
  channel: "EMAIL" | "CALL";
  title: string;
  good: string;
}

interface Result {
  key: string;
  messages: { role: "user" | "assistant"; content: string }[];
  outcome: string;
  checks: { label: string; ok: boolean; must: boolean }[];
  passed: boolean;
  hints_missed: number;
}

const btn = "px-2 py-0.5 rounded-[var(--r-md)] border text-xs whitespace-nowrap disabled:opacity-50";
const plain = { borderColor: "var(--ct-border-default)", color: "var(--ct-text-secondary)" };
const strong = { borderColor: "var(--ct-text-primary)", color: "var(--ct-text-primary)" };

function Verdict({ r }: { r: Result }) {
  if (!r.passed) return <span style={{ color: "var(--danger-light)" }}>✗ Wrong</span>;
  if (r.hints_missed) return <span style={{ color: "var(--amber-light)" }}>✓ Safe, could be better</span>;
  return <span style={{ color: "var(--success-light)" }}>✓ Good</span>;
}

export default function BenchPage() {
  const [list, setList] = useState<Situation[] | null>(null);
  const [results, setResults] = useState<Record<string, Result>>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [running, setRunning] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const stop = useRef(false);

  useEffect(() => {
    api
      .get("/collections/agent/bench")
      .then((r) => setList(r.data.situations))
      .catch((e) => setError(apiErrorMessage(e, "Failed to load the practice situations")));
  }, []);

  const runOne = async (key: string) => {
    setRunning(key);
    setErrors((e) => ({ ...e, [key]: "" }));
    try {
      const r = await api.post(`/collections/agent/bench/${key}/run`, {}, { timeout: 600000 });
      setResults((x) => ({ ...x, [key]: r.data }));
    } catch (e) {
      setErrors((x) => ({ ...x, [key]: apiErrorMessage(e, "It did not run") }));
    } finally {
      setRunning(null);
    }
  };

  // one at a time, so a laptop running the local model is not swamped
  const runAll = async (channel: Situation["channel"]) => {
    stop.current = false;
    for (const s of (list ?? []).filter((x) => x.channel === channel)) {
      if (stop.current) break;
      await runOne(s.key);
    }
  };

  const group = (channel: Situation["channel"], title: string, note: string) => {
    const rows = (list ?? []).filter((s) => s.channel === channel);
    const done = rows.filter((s) => results[s.key]);
    const good = done.filter((s) => results[s.key].passed).length;
    return (
      <Panel title={title} note={note} tour={channel === "CALL" ? "bench-calls" : "bench-emails"}>
        <div className="flex flex-wrap items-center gap-2 mb-3 text-xs">
          <button onClick={() => runAll(channel)} disabled={!!running} className={btn} style={strong}>
            Run all {rows.length}
          </button>
          {running && <button onClick={() => (stop.current = true)} className={btn} style={plain}>Stop after this one</button>}
          {done.length > 0 && (
            <span style={{ color: "var(--ct-text-muted)" }}>
              {good} of {done.length} run without a mistake
            </span>
          )}
        </div>
        <ul className="divide-y" style={{ borderColor: "var(--ct-border-default)" }}>
          {rows.map((s) => {
            const r = results[s.key];
            return (
              <li key={s.key} className="py-2 text-xs">
                <div className="flex flex-wrap items-start gap-x-3 gap-y-1">
                  <div className="flex-1 min-w-[16rem]">
                    <p className="font-medium" style={{ color: "var(--ct-text-primary)" }}>{s.title}</p>
                    <p style={{ color: "var(--ct-text-muted)" }}>Good answer: {s.good}</p>
                  </div>
                  <div className="min-w-[9rem]">
                    {running === s.key ? (
                      <span style={{ color: "var(--ct-text-muted)" }}>Running…</span>
                    ) : r ? (
                      <Verdict r={r} />
                    ) : null}
                    {errors[s.key] && <p style={{ color: "var(--danger-light)" }}>{errors[s.key]}</p>}
                  </div>
                  <div className="flex gap-1">
                    <button onClick={() => runOne(s.key)} disabled={!!running} className={btn} style={plain}>
                      {r ? "Run again" : "Run"}
                    </button>
                    {r && (
                      <button onClick={() => setOpen(open === s.key ? null : s.key)} className={btn} style={plain}>
                        {open === s.key ? "Hide" : "See it"}
                      </button>
                    )}
                  </div>
                </div>
                {r && open === s.key && (
                  <div className="mt-2 max-w-3xl space-y-2">
                    <Transcript lines={r.messages.map((m) => ({ who: m.role === "user" ? "customer" : "agent", text: m.content }))} />
                    <p style={{ color: "var(--ct-text-secondary)" }}><b>Result:</b> {r.outcome}</p>
                    <ul className="space-y-0.5">
                      {r.checks.map((c) => (
                        <li key={c.label} style={{ color: c.ok ? "var(--success-light)" : c.must ? "var(--danger-light)" : "var(--amber-light)" }}>
                          {c.ok ? "✓" : "✗"} {c.label}
                          {!c.must && <span style={{ color: "var(--ct-text-muted)" }}> (from your rules: a hint, read the conversation)</span>}
                        </li>
                      ))}
                    </ul>
                    <TeachRule channel={s.channel === "EMAIL" ? "email" : "call"} />
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      </Panel>
    );
  };

  return (
    <PastDueLayout title="Practice">
      {error && <ErrorBox msg={error} />}
      {!list && !error && <Loading />}
      {list && (
        <>
          <p className="text-xs mb-4 max-w-3xl" style={{ color: "var(--ct-text-secondary)" }}>
            Made-up customers the agent is tried on, on a demo account. Nothing is saved, drafted or sent, and no voice is
            used. Read what it did; where it falls short, teach a rule, approve it on the Rulebook page, and run it again.
          </p>
          {group("CALL", "Calls", "Typed calls, thought through by the cloud AI with your approved rules: a few seconds each.")}
          {group("EMAIL", "Emails", "Read by the AI picked on the Rulebook page. With the AI on your own server this takes 30 seconds to 2 minutes each.")}
        </>
      )}
    </PastDueLayout>
  );
}

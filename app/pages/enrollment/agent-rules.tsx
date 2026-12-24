import { useCallback, useEffect, useState } from "react";
import Layout from "../../components/Layout";
import EnrollmentAgentNav from "../../components/EnrollmentAgentNav";
import { ErrorBox, Loading, Panel } from "../../components/ReportBits";
import { Badge, btnStyle, fieldStyle, primaryStyle } from "../../components/LetterBits";
import api from "../../utils/api";
import { apiErrorMessage } from "../../utils/apiError";

// The company teaches the enrollment agent in plain words. The agent says how it
// understood each rule; it follows a rule only after a manager approves it.

interface Rule {
  id: number;
  rule_text: string;
  status: "DRAFT" | "APPROVED" | "RETIRED";
  kind: "SETTING" | "REJECT" | "GUIDANCE" | "LOCKED" | "UNCLEAR" | null;
  understood: string | null;
  question: string | null;
  created_by: string;
  approved_by: string | null;
  retired_by: string | null;
  retired_why: string | null;
}
interface Data {
  rules: Rule[];
  settings: { key: string; label: string; value: boolean | number; rule_id: number | null; range: [number, number] | null }[];
  locked: string[];
  is_manager: boolean;
  ai: "SERVER" | "CLOUD";
}

const KIND: Record<string, { text: string; tone: string }> = {
  SETTING: { text: "Changes a setting", tone: "var(--info-light)" },
  REJECT: { text: "Reject code", tone: "var(--success-light)" },
  GUIDANCE: { text: "For answers", tone: "var(--success-light)" },
  LOCKED: { text: "Not allowed", tone: "var(--danger-light)" },
  UNCLEAR: { text: "Has a question", tone: "var(--amber-light)" },
};
const GROUPS = [["DRAFT", "To review"], ["APPROVED", "The agent follows"], ["RETIRED", "Retired"]] as const;
const URL = "/enrollment-engine/agent/rules";

const btn = "px-2 py-0.5 rounded-[var(--r-md)] border text-xs whitespace-nowrap disabled:opacity-50";
const muted = { color: "var(--ct-text-muted)" };
const line = { borderColor: "var(--ct-border-default)" };

export default function EnrollmentAgentRulesPage() {
  const [data, setData] = useState<Data | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [text, setText] = useState("");
  const [editing, setEditing] = useState<{ id: number; text: string } | null>(null);

  const load = useCallback(
    () => api.get(URL).then((r) => setData(r.data)).catch((e) => setError(apiErrorMessage(e, "Could not load the rulebook"))),
    [],
  );
  useEffect(() => {
    load();
  }, [load]);

  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError(apiErrorMessage(e, "That did not work"));
    } finally {
      await load();
      setBusy(false);
    }
  };
  const add = () =>
    act(async () => {
      const r = await api.post(URL, { text });
      setText("");
      await api.post(`${URL}/${r.data.id}/read`);
    });
  const save = (e: { id: number; text: string }) =>
    act(async () => {
      await api.put(`${URL}/${e.id}`, { text: e.text });
      setEditing(null);
      await api.post(`${URL}/${e.id}/read`);
    });
  const retire = (id: number) => {
    const why = window.prompt("Why is this rule retired? (optional)");
    if (why !== null) act(() => api.post(`${URL}/${id}/retire`, { why }));
  };

  return (
    <Layout title="Enrollment Agent Rulebook">
      <EnrollmentAgentNav />
      {error && <ErrorBox msg={error} />}
      {!data && !error && <Loading />}
      {data && (
        <>
          <Panel
            title="Teach the agent a rule"
            note={`Write it as you would tell a new colleague. Leave out customer names and numbers. The ${data.ai === "CLOUD" ? "cloud AI reads the rule, so its text leaves your server" : "AI on your own server reads the rule"}. A reject code ("A13 means …") is read without AI.`}
          >
            <div className="space-y-2 max-w-3xl">
              <textarea
                value={text}
                onChange={(e) => setText(e.target.value)}
                rows={3}
                maxLength={1000}
                placeholder="Put an enrollment in the batch 10 days before it starts."
                aria-label="Rule"
                className="w-full rounded-[var(--r-md)] border px-2 py-1 text-sm"
                style={fieldStyle}
              />
              <button className={btn} style={primaryStyle} disabled={busy || text.trim().length < 5} onClick={add}>
                {busy ? "Working…" : "Add the rule"}
              </button>
            </div>
          </Panel>

          {GROUPS.map(([status, title]) => {
            const rows = data.rules.filter((r) => r.status === status);
            if (!rows.length) return null;
            return (
              <Panel key={status} title={`${title} (${rows.length})`}>
                <div className="space-y-2 max-w-3xl">
                  {rows.map((r) => (
                    <div key={r.id} className="rounded-[var(--r-md)] border p-3 text-xs space-y-1.5" style={line}>
                      <div className="flex items-center gap-2">
                        <span style={muted}>#{r.id}</span>
                        {r.kind && <Badge text={KIND[r.kind].text} tone={KIND[r.kind].tone} />}
                      </div>
                      {editing?.id === r.id ? (
                        <>
                          <textarea value={editing.text} onChange={(e) => setEditing({ id: r.id, text: e.target.value })} rows={3} aria-label="Change the rule" className="w-full rounded-[var(--r-md)] border px-2 py-1" style={fieldStyle} />
                          <div className="flex gap-1">
                            <button className={btn} style={primaryStyle} disabled={busy} onClick={() => save(editing)}>Save</button>
                            <button className={btn} style={btnStyle} onClick={() => setEditing(null)}>Cancel</button>
                          </div>
                        </>
                      ) : (
                        <p className="text-sm">{r.rule_text}</p>
                      )}
                      {r.understood && <p><span style={muted}>The agent: </span>{r.understood}</p>}
                      {r.question && <p style={{ color: "var(--amber-light)" }}>The agent asks: {r.question}</p>}
                      <p style={muted}>
                        Added by {r.created_by}
                        {r.approved_by && ` · approved by ${r.approved_by}`}
                        {r.retired_by && ` · retired by ${r.retired_by}${r.retired_why ? ` (${r.retired_why})` : ""}`}
                      </p>
                      <div className="flex flex-wrap gap-1">
                        {r.status === "DRAFT" && data.is_manager && r.kind && r.kind !== "LOCKED" && r.kind !== "UNCLEAR" && (
                          <button className={btn} style={primaryStyle} disabled={busy} onClick={() => act(() => api.post(`${URL}/${r.id}/approve`))}>Approve</button>
                        )}
                        {r.status === "DRAFT" && (
                          <>
                            <button className={btn} style={btnStyle} disabled={busy} onClick={() => setEditing({ id: r.id, text: r.rule_text })}>Change</button>
                            <button className={btn} style={btnStyle} disabled={busy} onClick={() => act(() => api.post(`${URL}/${r.id}/read`))}>Read again</button>
                          </>
                        )}
                        {r.status !== "RETIRED" && data.is_manager && (
                          <button className={btn} style={btnStyle} disabled={busy} onClick={() => retire(r.id)}>Retire</button>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              </Panel>
            );
          })}

          <Panel title="Settings now">
            <table className="text-xs w-full max-w-3xl">
              <tbody>
                {data.settings.map((s) => (
                  <tr key={s.key} className="border-t" style={line}>
                    <td className="py-1.5 pr-3">{s.label}{s.range && <span style={muted}> ({s.range[0]} to {s.range[1]})</span>}</td>
                    <td className="py-1.5 pr-3 font-medium">{typeof s.value === "boolean" ? (s.value ? "On" : "Off") : s.value}</td>
                    <td className="py-1.5" style={muted}>{s.rule_id ? `Rule #${s.rule_id}` : "Built in"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Panel>

          <Panel title="What no rule can change">
            <ul className="text-xs list-disc pl-5 space-y-0.5">
              {data.locked.map((l) => <li key={l}>{l[0].toUpperCase() + l.slice(1)}</li>)}
            </ul>
          </Panel>
        </>
      )}
    </Layout>
  );
}

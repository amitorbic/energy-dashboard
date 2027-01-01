import { useCallback, useEffect, useState } from "react";
import Layout from "../../../components/Layout";
import { AgentTabs, PaymentTabs, ReasonDialog } from "../../../components/PaymentParts";
import api from "../../../utils/api";
import { apiErrorMessage } from "../../../utils/apiError";
import { ErrorBox, Loading, Panel } from "../../../components/ReportBits";

// The payment agent's rulebook. Anyone writes a rule in plain words; the AI reads
// it back as one of the agent's settings; a manager approves it and it takes effect.
// The locked rules cannot be changed from here.

interface Rule {
  id: number;
  rule_text: string;
  status: "DRAFT" | "APPROVED" | "RETIRED";
  kind: "SETTING" | "LOCKED" | "NO_SETTING" | "UNCLEAR" | null;
  understood: string | null;
  question: string | null;
  read_at: string | null;
  created_by: string | null;
  created_at: string;
  approved_by: string | null;
  retired_by: string | null;
  retired_why: string | null;
}
interface Book {
  rules: Rule[];
  locked: string[];
  settings: { key: string; what: string; value: string; changed: boolean }[];
  is_manager: boolean;
  ai: string;
}

const btn = "px-2 py-0.5 rounded-[var(--r-md)] border text-xs whitespace-nowrap disabled:opacity-50";
const plain = { borderColor: "var(--ct-border-default)", color: "var(--ct-text-secondary)" };
const strong = { borderColor: "var(--ct-text-primary)", color: "var(--ct-text-primary)" };
const box = "w-full rounded-[var(--r-md)] border px-2 py-1 text-xs";
const boxStyle = { borderColor: "var(--ct-border-default)", background: "var(--ct-surface)", color: "var(--ct-text-primary)" };

const KIND: Record<string, string> = {
  SETTING: "Changes a setting",
  NO_SETTING: "Understood, but the agent has no setting for this yet",
  LOCKED: "Touches a locked rule: cannot be approved",
  UNCLEAR: "Not clear yet",
};

export default function PaymentRulesPage() {
  const [book, setBook] = useState<Book | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [editing, setEditing] = useState<{ id: number; text: string } | null>(null);
  const [retiring, setRetiring] = useState<Rule | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(
    () =>
      api
        .get<Book>("/payments/agent/rules")
        .then((r) => setBook(r.data))
        .catch((e) => setError(apiErrorMessage(e, "Failed to load the rules"))),
    [],
  );
  useEffect(() => {
    load();
  }, [load]);

  const act = async (key: string, run: () => Promise<unknown>) => {
    setBusy(key);
    setError(null);
    try {
      await run();
      await load();
      return true;
    } catch (e) {
      setError(apiErrorMessage(e, "Could not save"));
      return false;
    } finally {
      setBusy(null);
    }
  };

  return (
    <Layout title="Payments">
      <PaymentTabs />
      <AgentTabs />
      {error && <ErrorBox msg={error} />}
      {!book && !error && <Loading />}
      {book && (
        <div className="space-y-4">
          <Panel title="Locked rules" note="These always hold and cannot be changed here.">
            <ul className="list-disc pl-5 text-xs space-y-0.5" style={{ color: "var(--ct-text-primary)" }}>
              {book.locked.map((t) => <li key={t}>{t}</li>)}
            </ul>
          </Panel>

          <Panel title="Settings" note="What the agent works with now. An approved rule changes them.">
            <ul className="text-xs space-y-0.5" style={{ color: "var(--ct-text-primary)" }}>
              {book.settings.map((x) => <li key={x.key}>{x.what}: <b>{x.value}</b>{x.changed && " (set by a rule)"}</li>)}
            </ul>
          </Panel>

          <Panel
            title="Teach the agent a rule"
            note={`Write it in plain words, for every customer: no names, customer IDs, ESI IDs, phone numbers or emails. The ${book.ai === "CLOUD" ? "cloud" : "server"} AI reads it back so you can check it was understood. A manager approves it.`}
          >
            <form
              className="space-y-2"
              onSubmit={async (e) => {
                e.preventDefault();
                if (await act("new", () => api.post("/payments/agent/rules", { rule_text: draft }))) setDraft("");
              }}
            >
              <textarea value={draft} onChange={(e) => setDraft(e.target.value)} rows={3} className={box} style={boxStyle}
                aria-label="New rule" placeholder="For example: show me every adjustment above $500." />
              <button type="submit" disabled={busy === "new" || draft.trim().length < 5} className={btn} style={strong}>Add rule</button>
            </form>
          </Panel>

          <Panel title="Rules" note={book.is_manager ? undefined : "Only a manager can approve or retire a rule."}>
            {book.rules.length === 0 ? (
              <p className="text-xs" style={{ color: "var(--ct-text-muted)" }}>No rules yet.</p>
            ) : (
              <ul className="divide-y text-xs" style={{ borderColor: "var(--ct-border-default)" }}>
                {book.rules.map((r) => (
                  <li key={r.id} className="py-2 space-y-1" style={{ color: "var(--ct-text-primary)", opacity: r.status === "RETIRED" ? 0.6 : 1 }}>
                    {editing?.id === r.id ? (
                      <div className="space-y-1">
                        <textarea value={editing.text} onChange={(e) => setEditing({ id: r.id, text: e.target.value })} rows={3} className={box} style={boxStyle} aria-label="Edit rule" />
                        <div className="flex gap-1">
                          <button
                            className={btn}
                            style={strong}
                            disabled={busy === `e${r.id}`}
                            onClick={async () => {
                              if (await act(`e${r.id}`, () => api.put(`/payments/agent/rules/${r.id}`, { rule_text: editing.text }))) setEditing(null);
                            }}
                          >
                            Save
                          </button>
                          <button className={btn} style={plain} onClick={() => setEditing(null)}>Cancel</button>
                        </div>
                      </div>
                    ) : (
                      <p className="font-medium">{r.rule_text}</p>
                    )}
                    <p style={{ color: "var(--ct-text-muted)" }}>
                      {r.status === "DRAFT" ? "Draft" : r.status === "APPROVED" ? `Approved by ${r.approved_by}` : `Retired by ${r.retired_by}: ${r.retired_why ?? ""}`}
                      {r.created_by && ` · written by ${r.created_by}`}
                    </p>
                    {r.read_at && (
                      <div className="rounded-[var(--r-md)] border px-2 py-1" style={{ borderColor: "var(--ct-border-default)" }}>
                        <p><b>{r.kind ? KIND[r.kind] ?? r.kind : ""}.</b> {r.understood}</p>
                        {r.question && <p style={{ color: "var(--amber-light)" }}>Question: {r.question}</p>}
                      </div>
                    )}
                    {r.status !== "RETIRED" && (
                      <div className="flex flex-wrap gap-1">
                        {r.status === "DRAFT" && (
                          <>
                            <button className={btn} style={plain} disabled={busy === `r${r.id}`}
                              onClick={() => act(`r${r.id}`, () => api.post(`/payments/agent/rules/${r.id}/read`))}>
                              {busy === `r${r.id}` ? "Reading…" : r.read_at ? "Read again" : "Have the AI read it"}
                            </button>
                            <button className={btn} style={plain} onClick={() => setEditing({ id: r.id, text: r.rule_text })}>Edit</button>
                            {book.is_manager && r.kind === "SETTING" && (
                              <button className={btn} style={strong} disabled={busy === `a${r.id}`}
                                onClick={() => act(`a${r.id}`, () => api.post(`/payments/agent/rules/${r.id}/approve`))}>
                                Approve
                              </button>
                            )}
                          </>
                        )}
                        {book.is_manager && (
                          <button className={btn} style={plain} onClick={() => setRetiring(r)}>Retire</button>
                        )}
                      </div>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </Panel>
        </div>
      )}
      {retiring && (
        <ReasonDialog title="Retire this rule?" about={<p>{retiring.rule_text}</p>} button="Retire" onClose={() => setRetiring(null)}
          effect="If it set a value, the agent goes back to the value it had without a rule."
          onRun={async (why) => {
            await api.post(`/payments/agent/rules/${retiring.id}/retire`, { why });
            setRetiring(null);
            await load();
          }} />
      )}
    </Layout>
  );
}

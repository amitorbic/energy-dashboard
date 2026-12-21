import { useCallback, useEffect, useState } from "react";
import PastDueLayout from "../../components/PastDueLayout";
import api from "../../utils/api";
import { apiErrorMessage } from "../../utils/apiError";
import { ErrorBox, Loading, Panel, money } from "../../components/ReportBits";
import { Badge, fieldStyle, primaryStyle } from "../../components/LetterBits";

// The agent's rulebook: the company teaches the agent in plain words. The
// agent says how it understood each rule, a manager approves it, and from then
// on the agent follows it and names it in its reasons.

interface Rule {
  id: number;
  rule_text: string;
  status: "DRAFT" | "APPROVED" | "RETIRED";
  kind: "SETTING" | "GUIDANCE" | "CALL" | "LOCKED" | "UNCLEAR" | null;
  setting_key: string | null;
  setting_label: string | null;
  setting_value: string | null;
  understood: string | null;
  question: string | null;
  impact: { checked?: number; changed?: number; moves?: Record<string, number>; note?: string } | null;
  read_by: string | null;
  created_by: string;
  created_at: string;
  approved_by: string | null;
  approved_at: string | null;
  retired_by: string | null;
  retired_why: string | null;
}
interface Setting {
  key: string;
  label: string;
  help: string;
  kind: "bool" | "money";
  value: boolean | number | null;
  rule_id: number | null;
}
interface AI {
  provider: "SERVER" | "CLOUD";
  local_model: string;
  local?: { running: boolean; models: string[] };
}
interface Data {
  rules: Rule[];
  settings: Setting[];
  locked: string[];
  is_manager: boolean;
  is_admin: boolean;
}

const KIND: Record<string, { text: string; tone?: string; say: string }> = {
  SETTING: { text: "Changes a setting", tone: "var(--info-light)", say: "This rule changes one of the agent's settings." },
  GUIDANCE: { text: "Understanding customers", tone: "var(--success-light)", say: "Used in emails and on calls." },
  CALL: { text: "Calls", tone: "var(--success-light)", say: "How the agent talks on calls." },
  LOCKED: { text: "Not allowed", tone: "var(--danger-light)", say: "This would change something fixed by law or the playbook." },
  UNCLEAR: { text: "Has a question", tone: "var(--amber-light)", say: "The agent needs an answer before it can follow this rule." },
};

const btn = "px-2 py-0.5 rounded-[var(--r-md)] border text-xs whitespace-nowrap disabled:opacity-50";
const plain = { borderColor: "var(--ct-border-default)", color: "var(--ct-text-secondary)" };
const muted = { color: "var(--ct-text-muted)" };

const EXAMPLES = [
  "DEBIT ADJ on the weekly sheet is the open adjustment balance. It only goes away when the adjustment is paid, waived or written off.",
  "Do not send a disconnect notice for a balance under $75.",
  "When a customer writes that they mailed a check, treat it as already paid and ask for the check number.",
  "On calls, say the amount once. Do not repeat it unless the customer asks.",
];

const showValue = (s: Setting) =>
  s.kind === "bool" ? (s.value ? "On" : "Off") : s.value == null ? "State default" : money(Number(s.value), 2);

function AIPanel({ isAdmin }: { isAdmin: boolean }) {
  const [ai, setAi] = useState<AI | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const load = useCallback(
    () =>
      api
        .get("/collections/agent/ai")
        .then((r) => setAi(r.data))
        .catch((e) => setError(apiErrorMessage(e, "Could not load the AI setting"))),
    [],
  );
  useEffect(() => {
    load();
  }, [load]);

  const save = async (provider: AI["provider"], local_model?: string) => {
    setBusy(true);
    setError(null);
    try {
      await api.put("/collections/agent/ai", { provider, local_model: local_model ?? null });
      await load();
    } catch (e) {
      setError(apiErrorMessage(e, "Could not save"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Panel
      title="Which AI reads emails and rules"
      tour="rules-ai"
      note="Own server: the AI runs on your server; nothing leaves it. Cloud: faster and stronger, but the text goes to an outside AI service. Live phone calls always use the cloud AI for now."
    >
      {error && <ErrorBox msg={error} />}
      {!ai && !error && <Loading />}
      {ai && (
        <div className="text-xs space-y-2 max-w-3xl">
          <div className="flex flex-wrap gap-4">
            {(["SERVER", "CLOUD"] as const).map((p) => (
              <label key={p} className="flex items-center gap-1.5">
                <input
                  type="radio"
                  name="ai"
                  checked={ai.provider === p}
                  disabled={!isAdmin || busy}
                  onChange={() => save(p, p === "SERVER" ? ai.local_model || undefined : undefined)}
                />
                {p === "SERVER" ? `AI on your own server${ai.local_model ? ` (${ai.local_model})` : ""}` : "Cloud AI"}
              </label>
            ))}
          </div>
          <p style={muted}>
            AI on your own server:{" "}
            {ai.local?.running ? (
              <>
                running · installed:{" "}
                {ai.local.models.length ? (
                  <select
                    value={ai.local_model}
                    disabled={!isAdmin || busy}
                    onChange={(e) => e.target.value && save(ai.provider, e.target.value)}
                    className="rounded-[var(--r-md)] border px-1 py-0.5"
                    style={fieldStyle}
                    aria-label="Local model"
                  >
                    {!ai.local.models.includes(ai.local_model) && <option value="">chosen model not installed</option>}
                    {ai.local.models.map((m) => (
                      <option key={m} value={m}>{m}</option>
                    ))}
                  </select>
                ) : (
                  "no models"
                )}
              </>
            ) : (
              <span style={{ color: "var(--amber-light)" }}>not running on this server</span>
            )}
            {!isAdmin && " · Only an admin can change this."}
          </p>
        </div>
      )}
    </Panel>
  );
}

function RuleCard({
  r,
  busy,
  isManager,
  onRead,
  onApprove,
  onRetire,
  onEdit,
}: {
  r: Rule;
  busy: boolean;
  isManager: boolean;
  onRead: () => void;
  onApprove: () => void;
  onRetire: () => void;
  onEdit: (text: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(r.rule_text);
  const k = r.kind ? KIND[r.kind] : null;
  return (
    <div className="rounded-[var(--r-md)] border p-3 text-xs space-y-1.5" style={{ borderColor: "var(--ct-border-default)" }}>
      <div className="flex flex-wrap items-center gap-2">
        <span style={muted}>#{r.id}</span>
        {k && <Badge text={k.text} tone={k.tone} />}
        {r.status !== "DRAFT" && <Badge text={r.status === "APPROVED" ? "Followed" : "Retired"} />}
      </div>
      {editing ? (
        <div className="space-y-1">
          <textarea value={text} onChange={(e) => setText(e.target.value)} rows={3} className="w-full rounded-[var(--r-md)] border px-2 py-1" style={fieldStyle} />
          <div className="flex gap-1">
            <button className={btn} style={primaryStyle} disabled={busy} onClick={() => (onEdit(text), setEditing(false))}>Save</button>
            <button className={btn} style={plain} onClick={() => (setText(r.rule_text), setEditing(false))}>Cancel</button>
          </div>
        </div>
      ) : (
        <p className="text-sm" style={{ color: "var(--ct-text-primary)" }}>{r.rule_text}</p>
      )}
      {r.understood && (
        <p>
          <span style={muted}>{r.kind === "SETTING" ? "If approved: " : "The agent: "}</span>
          {r.understood}
        </p>
      )}
      {r.question && <p style={{ color: "var(--amber-light)" }}>The agent asks: {r.question}</p>}
      {r.impact?.note && <p style={muted}>{r.impact.note}</p>}
      {r.impact?.checked != null && (
        <p style={muted}>
          On the {r.impact.checked} test accounts: {r.impact.changed ? `${r.impact.changed} would get a different next step` : "no next step changes today"}
          {r.impact.moves && Object.keys(r.impact.moves).length > 0 && (
            <> ({Object.entries(r.impact.moves).map(([m, n]) => `${m}: ${n}`).join("; ")})</>
          )}
        </p>
      )}
      {r.kind === "UNCLEAR" && <p style={muted}>{k?.say}</p>}
      <p style={muted}>
        Added by {r.created_by}
        {r.read_by && ` · read by ${r.read_by}`}
        {r.approved_by && ` · approved by ${r.approved_by}`}
        {r.retired_by && ` · retired by ${r.retired_by}${r.retired_why ? ` (${r.retired_why})` : ""}`}
      </p>
      <div className="flex flex-wrap gap-1 pt-1">
        {r.status === "DRAFT" && (
          <>
            <button className={btn} style={r.kind ? plain : primaryStyle} disabled={busy} onClick={onRead}>
              {busy ? "The agent is reading…" : r.kind ? "Read again" : "Ask the agent to read it"}
            </button>
            <button className={btn} style={plain} disabled={busy} onClick={() => setEditing(true)}>
              {r.question ? "Answer by changing the rule" : "Change"}
            </button>
            {isManager && (r.kind === "SETTING" || r.kind === "GUIDANCE" || r.kind === "CALL") && (
              <button className={btn} style={primaryStyle} disabled={busy} onClick={onApprove}>Approve: the agent follows it</button>
            )}
          </>
        )}
        {isManager && r.status !== "RETIRED" && (
          <button className={btn} style={plain} disabled={busy} onClick={onRetire}>Retire</button>
        )}
      </div>
    </div>
  );
}

export default function RulesPage() {
  const [data, setData] = useState<Data | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<number | "add" | null>(null);
  const [text, setText] = useState("");
  const [done, setDone] = useState<string | null>(null);

  const load = useCallback(
    () =>
      api
        .get("/collections/agent/rules")
        .then((r) => setData(r.data))
        .catch((e) => setError(apiErrorMessage(e, "Failed to load the rulebook"))),
    [],
  );
  useEffect(() => {
    load();
  }, [load]);

  const act = async (key: number | "add", fn: () => Promise<void>, fail: string) => {
    setBusy(key);
    setError(null);
    setDone(null);
    try {
      await fn();
      await load();
    } catch (e) {
      setError(apiErrorMessage(e, fail));
    } finally {
      setBusy(null);
    }
  };

  const add = () =>
    act(
      "add",
      async () => {
        const r = await api.post("/collections/agent/rules", { text });
        setText("");
        await api.post(`/collections/agent/rules/${r.data.id}/read`);
      },
      "The rule could not be added",
    );
  const read = (id: number) => act(id, async () => void (await api.post(`/collections/agent/rules/${id}/read`)), "The agent could not read the rule");
  const edit = (id: number, t: string) => act(id, async () => void (await api.put(`/collections/agent/rules/${id}`, { text: t })), "Could not save");
  const approve = (id: number) =>
    act(id, async () => {
      const r = await api.post(`/collections/agent/rules/${id}/approve`);
      setDone(`Rule #${id} approved. The agent re-planned ${r.data.replanned} accounts with it.`);
    }, "Could not approve");
  const retire = (id: number) => {
    const why = window.prompt("Why is this rule retired? (optional)") ?? null;
    return act(id, async () => {
      const r = await api.post(`/collections/agent/rules/${id}/retire`, { why });
      setDone(`Rule #${id} retired. The agent re-planned ${r.data.replanned} accounts without it.`);
    }, "Could not retire");
  };

  const groups = data
    ? ([
        ["To review", data.rules.filter((r) => r.status === "DRAFT")],
        ["The agent follows", data.rules.filter((r) => r.status === "APPROVED")],
        ["Retired", data.rules.filter((r) => r.status === "RETIRED")],
      ] as const)
    : [];

  return (
    <PastDueLayout title="Rulebook">
      {error && <ErrorBox msg={error} />}
      {done && <p className="text-xs mb-3" style={{ color: "var(--success-light)" }}>{done}</p>}
      {!data && !error && <Loading />}
      {data && (
        <>
          <Panel
            title="Teach the agent a rule"
            tour="rules-add"
            note="Write it the way you would explain it to a new collector. The agent says how it understood it; nothing changes until a manager approves. Do not put customer names or numbers in a rule."
          >
            <div className="space-y-2 text-xs max-w-3xl">
              <textarea
                value={text}
                onChange={(e) => setText(e.target.value)}
                rows={3}
                placeholder="For example: customers usually pay the bill and leave the late fee; never send a disconnect notice for the fee alone."
                className="w-full rounded-[var(--r-md)] border px-2 py-1"
                style={fieldStyle}
                aria-label="Rule"
              />
              <div className="flex flex-wrap items-center gap-1">
                <span style={muted}>Examples:</span>
                {EXAMPLES.map((e, i) => (
                  <button key={i} onClick={() => setText(e)} className={btn} style={plain}>{e.slice(0, 32)}…</button>
                ))}
              </div>
              <button className={btn} style={primaryStyle} disabled={busy !== null || text.trim().length < 5} onClick={add}>
                {busy === "add" ? "The agent is reading… (a local model can take a minute)" : "Add and ask the agent to read it"}
              </button>
            </div>
          </Panel>

          {groups.map(([title, rows]) =>
            rows.length ? (
              <Panel key={title} title={`${title} (${rows.length})`} tour={title === "To review" ? "rules-review" : undefined}>
                <div className="space-y-2 max-w-3xl">
                  {rows.map((r) => (
                    <RuleCard
                      key={r.id}
                      r={r}
                      busy={busy === r.id}
                      isManager={data.is_manager}
                      onRead={() => read(r.id)}
                      onApprove={() => approve(r.id)}
                      onRetire={() => retire(r.id)}
                      onEdit={(t) => edit(r.id, t)}
                    />
                  ))}
                </div>
              </Panel>
            ) : null,
          )}

          <Panel title="The agent's settings now" tour="rules-settings" note="What the approved rules have set. A rule can only move a setting inside its allowed range.">
            <table className="text-xs w-full max-w-3xl">
              <tbody>
                {data.settings.map((s) => (
                  <tr key={s.key} className="border-t" style={{ borderColor: "var(--ct-border-default)" }}>
                    <td className="py-1.5 pr-3">
                      {s.label}
                      <div style={muted}>{s.help}</div>
                    </td>
                    <td className="py-1.5 pr-3 whitespace-nowrap font-medium">{showValue(s)}</td>
                    <td className="py-1.5 whitespace-nowrap" style={muted}>{s.rule_id ? `rule #${s.rule_id}` : "built in"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Panel>

          <Panel title="What no rule can change" note="Fixed by the state regulator or by the playbook. The agent marks a rule that tries as Not allowed.">
            <ul className="text-xs list-disc pl-5 space-y-0.5 max-w-3xl" style={{ color: "var(--ct-text-secondary)" }}>
              {data.locked.map((l) => (
                <li key={l}>{l[0].toUpperCase() + l.slice(1)}</li>
              ))}
            </ul>
          </Panel>

          <AIPanel isAdmin={data.is_admin} />
        </>
      )}
    </PastDueLayout>
  );
}

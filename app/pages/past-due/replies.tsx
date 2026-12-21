import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import PastDueLayout from "../../components/PastDueLayout";
import api from "../../utils/api";
import { apiErrorMessage } from "../../utils/apiError";
import { ErrorBox, Loading, Panel, Table, money } from "../../components/ReportBits";
import { STATUS_TEXT, OutboxItem, fieldStyle, primaryStyle } from "../../components/LetterBits";

// Customer emails the agent read: what they wrote, what it did, and the answer
// it drafted. No mailbox is connected: emails are pasted here, demo accounts only.

interface ReplyRow {
  id: number;
  account_id: number;
  customer_name: string;
  account_number: string;
  body: string;
  language: string;
  outcome: string;
  summary: string;
  outbox_id: number | null;
  answer_name: string | null;
  answer_status: OutboxItem["status"] | null;
  handoff: string | null;
  needs_person: boolean;
  stop_emails: boolean;
  handled_by: string | null;
  created_at: string;
}
interface DemoAccount {
  id: number;
  account_number: string;
  customer_name: string;
  customer_email: string | null;
  total_due: number;
  track: string;
}

const OUTCOME: Record<string, string> = {
  PROMISED: "Promise to pay saved",
  PLAN: "Payment plan saved",
  MANAGER: "Sent to a manager",
  ANSWERED: "Answer drafted",
  HANDOFF: "Needs a person",
  NOTHING: "Nothing to do",
};

const SAMPLES: { name: string; text: string }[] = [
  { name: "Will pay tomorrow", text: "Hi, sorry about that. I will pay the full amount tomorrow.\n\nThanks" },
  { name: "Pays in 30 days", text: "We are short this month. We can pay the bill in 30 days, is that ok?" },
  { name: "Payment plan", text: "I can't pay all of it at once. I can pay $100 today and the rest in three weeks." },
  { name: "Already paid", text: "This was already paid by check last Tuesday. Please check your records." },
  { name: "Bill is wrong", text: "This bill is double what we normally pay. We were closed half the month. Can someone check the meter reading?" },
  { name: "Has a lawyer", text: "We filed for bankruptcy last month. Please contact our attorney." },
  { name: "Spanish", text: "Buenos días, voy a pagar la cuenta completa mañana. Por favor no me llamen más." },
];

const btn = "px-2 py-0.5 rounded-[var(--r-md)] border text-xs whitespace-nowrap disabled:opacity-50";
const plain = { borderColor: "var(--ct-border-default)", color: "var(--ct-text-secondary)" };

function Result({ r }: { r: ReplyRow }) {
  return (
    <div className="min-w-[16rem]">
      <p className="font-medium">{OUTCOME[r.outcome] ?? r.outcome}</p>
      <p style={{ color: "var(--ct-text-secondary)" }}>{r.summary}</p>
      {r.outbox_id && r.answer_name && (
        <p>
          <Link href="/past-due/outbox" className="underline">{r.answer_name}</Link>
          <span style={{ color: "var(--ct-text-muted)" }}>
            {" "}· #{r.outbox_id}{r.answer_status ? ` · ${STATUS_TEXT[r.answer_status]}` : ""}
          </span>
        </p>
      )}
      {r.stop_emails && <p style={{ color: "var(--amber-light)" }}>Emails and letters to this customer are paused.</p>}
      {r.needs_person && r.handoff && <p style={{ color: "var(--amber-light)" }}>For a person: {r.handoff}</p>}
      {r.handled_by && <p style={{ color: "var(--ct-text-muted)" }}>Handled by {r.handled_by}</p>}
    </div>
  );
}

export default function RepliesPage() {
  const [data, setData] = useState<{ rows: ReplyRow[]; accounts: DemoAccount[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<number | null>(null);
  const [busy, setBusy] = useState<number | "read" | null>(null);
  const [account, setAccount] = useState("");
  const [body, setBody] = useState("");
  const [fromEmail, setFromEmail] = useState("");
  const [result, setResult] = useState<ReplyRow | null>(null);

  const load = useCallback(
    () =>
      api
        .get("/collections/agent/replies")
        .then((r) => setData(r.data))
        .catch((e) => setError(apiErrorMessage(e, "Failed to load the replies"))),
    [],
  );
  useEffect(() => {
    load();
  }, [load]);

  const act = async (key: number | "read", fn: () => Promise<void>, fail: string) => {
    setBusy(key);
    setError(null);
    try {
      await fn();
      await load();
    } catch (e) {
      setError(apiErrorMessage(e, fail));
    } finally {
      setBusy(null);
    }
  };

  const read = () => {
    setResult(null);
    return act(
      "read",
      async () => {
        const r = await api.post(`/collections/agent/accounts/${account}/reply`, { body, from_email: fromEmail.trim() || null });
        setResult(r.data);
        setBody("");
      },
      "The email could not be read",
    );
  };
  const handled = (id: number) =>
    act(id, async () => void (await api.post(`/collections/agent/replies/${id}/handled`)), "Could not save");

  return (
    <PastDueLayout title="Replies">
      {error && <ErrorBox msg={error} />}
      {!data && !error && <Loading />}
      {data && (
        <>
          <Panel
            title="Try a customer email"
            tour="reply-try"
            note="Demo accounts only: the text goes to the AI picked on the Rulebook page (on your own server or in the cloud), so use made-up emails. The result is saved on the account and the answer waits in the Outbox. Nothing is emailed."
          >
            <div className="space-y-2 text-xs max-w-3xl">
              <select
                value={account}
                onChange={(e) => {
                  setAccount(e.target.value);
                  setFromEmail(data.accounts.find((a) => String(a.id) === e.target.value)?.customer_email ?? "");
                }}
                className="w-full rounded-[var(--r-md)] border px-2 py-1"
                style={fieldStyle}
                aria-label="Account"
              >
                <option value="">Choose the account that replied…</option>
                {data.accounts.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.account_number} · {a.customer_name} · {money(a.total_due, 2)} · {a.track === "ACTIVE" ? "active" : "inactive"}
                  </option>
                ))}
              </select>
              <div className="flex flex-wrap items-center gap-1">
                <span style={{ color: "var(--ct-text-muted)" }}>Examples:</span>
                {SAMPLES.map((s) => (
                  <button key={s.name} onClick={() => setBody(s.text)} className={btn} style={plain}>{s.name}</button>
                ))}
              </div>
              <input
                type="email"
                value={fromEmail}
                onChange={(e) => setFromEmail(e.target.value)}
                placeholder="From (sender's email address)"
                className="w-full rounded-[var(--r-md)] border px-2 py-1"
                style={fieldStyle}
                aria-label="From"
              />
              <p style={{ color: "var(--ct-text-muted)" }}>
                Filled in with the email on record. Change it to test a reply from someone else: only the email on
                record can ask us to stop writing.
              </p>
              <textarea
                value={body}
                onChange={(e) => setBody(e.target.value)}
                rows={6}
                placeholder="What the customer wrote"
                className="w-full rounded-[var(--r-md)] border px-2 py-1 leading-relaxed"
                style={fieldStyle}
                aria-label="Customer email"
              />
              <button
                onClick={read}
                disabled={!account || !body.trim() || busy !== null}
                className="px-3 py-1 rounded-[var(--r-md)] text-xs font-medium disabled:opacity-50"
                style={primaryStyle}
              >
                {busy === "read" ? "Reading…" : "Let the agent read it"}
              </button>
              {result && (
                <div className="rounded-[var(--r-md)] border p-3" style={{ borderColor: "var(--ct-border-default)", color: "var(--ct-text-primary)" }}>
                  <Result r={result} />
                </div>
              )}
            </div>
          </Panel>

          <Panel title="Emails the agent read" tour="reply-list" note="The ones a person has to follow up are on top.">
            <Table<ReplyRow>
              rows={data.rows}
              rowKey={(r) => r.id}
              empty="No emails yet. Try one above."
              expand={(r) =>
                open === r.id ? (
                  <p className="max-w-3xl whitespace-pre-wrap rounded-[var(--r-md)] border p-3" style={plain}>{r.body}</p>
                ) : null
              }
              cols={[
                {
                  head: "Customer",
                  cell: (r) => (
                    <div className="min-w-[11rem]">
                      <Link href={`/past-due/${r.account_id}`} className="font-medium hover:underline">{r.customer_name}</Link>
                      <p style={{ color: "var(--ct-text-muted)" }}>{r.account_number}{r.language !== "English" && ` · ${r.language}`}</p>
                    </div>
                  ),
                },
                { head: "When", cell: (r) => <span className="whitespace-nowrap">{new Date(r.created_at).toLocaleString()}</span> },
                { head: "Result", cell: (r) => <Result r={r} /> },
                {
                  head: "",
                  cell: (r) => (
                    <div className="flex flex-wrap gap-1">
                      <button onClick={() => setOpen(open === r.id ? null : r.id)} className={btn} style={plain}>
                        {open === r.id ? "Hide" : "Email"}
                      </button>
                      {r.needs_person && (
                        <button onClick={() => handled(r.id)} disabled={busy !== null} className={btn} style={{ borderColor: "var(--ct-text-primary)", color: "var(--ct-text-primary)" }}>
                          Mark handled
                        </button>
                      )}
                    </div>
                  ),
                },
              ]}
            />
          </Panel>
        </>
      )}
    </PastDueLayout>
  );
}

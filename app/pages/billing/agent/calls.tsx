import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import BillingEngineLayout from "../../../components/BillingEngineLayout";
import BillingTestCall, { OUTCOME, Transcript } from "../../../components/BillingTestCall";
import api from "../../../utils/api";
import { apiErrorMessage } from "../../../utils/apiError";
import { ErrorBox, Loading, Panel, Table } from "../../../components/ReportBits";

// Billing calls the agent answered, and what callers asked for. A request waits
// for a person; deciding it only records the decision.

interface CallRow {
  id: number;
  customer_id: string;
  status: "ACTIVE" | "ENDED";
  outcome: string | null;
  summary: string | null;
  language: string;
  messages: { role: "user" | "assistant"; content: string }[];
  needs_person: boolean;
  handled_by: string | null;
  started_at: string;
}
interface RequestRow {
  id: number;
  call_id: number;
  kind: "DISPUTE" | "RESEND" | "DELIVERY";
  customer_id: string;
  invoice_id: number | null;
  details: string;
  status: "PENDING" | "APPROVED" | "DECLINED";
  created_at: string;
  decided_by: string | null;
  decided_note: string | null;
}
interface Demo {
  customer_id: string;
  last_bill: string | null;
}

const KIND = { DISPUTE: "Dispute", RESEND: "Send the bill again", DELIVERY: "Change bill delivery" };
const btn = "px-2 py-0.5 rounded-[var(--r-md)] border text-xs whitespace-nowrap disabled:opacity-50";
const plain = { borderColor: "var(--ct-border-default)", color: "var(--ct-text-secondary)" };
const strong = { borderColor: "var(--ct-text-primary)", color: "var(--ct-text-primary)" };

export default function BillingCallsPage() {
  const [calls, setCalls] = useState<CallRow[] | null>(null);
  const [requests, setRequests] = useState<RequestRow[]>([]);
  const [demo, setDemo] = useState<Demo[]>([]);
  const [pick, setPick] = useState("");
  const [testing, setTesting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<number | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(
    () =>
      api
        .get("/billing-engine/agent/calls")
        .then((r) => {
          setCalls(r.data.calls);
          setRequests(r.data.requests);
        })
        .catch((e) => setError(apiErrorMessage(e, "Failed to load the calls"))),
    [],
  );
  useEffect(() => {
    load();
    api
      .get<Demo[]>("/billing-engine/agent/calls/demo-customers")
      .then((r) => {
        setDemo(r.data);
        if (r.data.length) setPick(r.data[0].customer_id);
      })
      .catch(() => {});
  }, [load]);

  const act = async (key: string, run: () => Promise<unknown>) => {
    setBusy(key);
    setError(null);
    try {
      await run();
      await load();
    } catch (e) {
      setError(apiErrorMessage(e, "Could not save"));
    } finally {
      setBusy(null);
    }
  };
  const decide = (r: RequestRow, approve: boolean) => {
    const note = window.prompt(approve ? "Approve: note (optional)" : "Decline: why? (optional)") ?? null;
    if (note === null) return;
    act(`r${r.id}`, () => api.post(`/billing-engine/agent/requests/${r.id}/decide`, { approve, note: note || null }));
  };

  return (
    <BillingEngineLayout title="Billing calls">
      <div className="flex flex-wrap items-center gap-3 mb-4 text-xs">
        <h1 className="text-lg font-semibold mr-auto" style={{ color: "var(--ct-text-primary)" }}>Billing agent: calls</h1>
        <Link href="/billing/agent" className="hover:underline">Today</Link>
        <Link href="/billing/agent/rules" className="hover:underline">Rules</Link>
      </div>
      {error && <ErrorBox msg={error} />}

      <div className="space-y-4">
        <Panel
          title="Test call"
          note="Only DEMO customers with a posted bill can be called about, because the conversation goes to outside AI and voice services."
        >
          {demo.length === 0 ? (
            <p className="text-xs" style={{ color: "var(--ct-text-muted)" }}>No DEMO customer has a posted bill yet.</p>
          ) : testing ? (
            <BillingTestCall customerId={pick} onEnded={load} />
          ) : (
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <label className="flex items-center gap-1.5">
                Customer
                <select
                  value={pick}
                  onChange={(e) => setPick(e.target.value)}
                  className="rounded-[var(--r-md)] border px-2 py-1"
                  style={{ borderColor: "var(--ct-border-default)", background: "var(--ct-surface)" }}
                >
                  {demo.map((d) => (
                    <option key={d.customer_id} value={d.customer_id}>
                      {d.customer_id}{d.last_bill ? ` (bill ${d.last_bill})` : ""}
                    </option>
                  ))}
                </select>
              </label>
              <button onClick={() => setTesting(true)} className={btn} style={strong}>Open the test call</button>
            </div>
          )}
          {testing && (
            <button onClick={() => { setTesting(false); load(); }} className={`${btn} mt-2`} style={plain}>Close</button>
          )}
        </Panel>

        <Panel title="What callers asked for" note="Nothing changes on the bill or the customer until a person makes the change on its own screen.">
          <Table<RequestRow>
            rows={requests}
            rowKey={(r) => r.id}
            empty="Nothing asked for yet."
            cols={[
              { head: "Request", cell: (r) => <span className="font-medium whitespace-nowrap">{KIND[r.kind] ?? r.kind}</span> },
              { head: "Customer ID", cell: (r) => r.customer_id },
              { head: "What was asked", cell: (r) => <span className="block min-w-[16rem]">{r.details}</span> },
              { head: "When", cell: (r) => <span className="whitespace-nowrap">{r.created_at}</span> },
              {
                head: "Status",
                cell: (r) =>
                  r.status === "PENDING" ? (
                    <div className="flex gap-1">
                      <button disabled={busy === `r${r.id}`} onClick={() => decide(r, true)} className={btn} style={strong}>Approve</button>
                      <button disabled={busy === `r${r.id}`} onClick={() => decide(r, false)} className={btn} style={plain}>Decline</button>
                    </div>
                  ) : (
                    <span>
                      {r.status === "APPROVED" ? "Approved" : "Declined"} by {r.decided_by}
                      {r.decided_note && <span className="block" style={{ color: "var(--ct-text-muted)" }}>{r.decided_note}</span>}
                    </span>
                  ),
              },
            ]}
          />
        </Panel>

        {!calls && !error && <Loading />}
        {calls && (
          <Panel title="Calls" note="Calls a colleague has to follow up are on top.">
            <Table<CallRow>
              rows={calls}
              rowKey={(r) => r.id}
              empty="No calls yet."
              expand={(r) =>
                open === r.id ? (
                  <div className="max-w-3xl">
                    <Transcript lines={r.messages.map((m) => ({ who: m.role === "user" ? "customer" : "agent", text: m.content }))} />
                  </div>
                ) : null
              }
              cols={[
                { head: "Customer ID", cell: (r) => <span className="whitespace-nowrap">{r.customer_id}{r.language !== "English" && ` · ${r.language}`}</span> },
                { head: "When", cell: (r) => <span className="whitespace-nowrap">{r.started_at ? new Date(r.started_at).toLocaleString() : ""}</span> },
                {
                  head: "Result",
                  cell: (r) => (
                    <div className="min-w-[16rem]">
                      <p className="font-medium">{r.outcome ? OUTCOME[r.outcome] ?? r.outcome : "Not finished"}</p>
                      <p style={{ color: "var(--ct-text-secondary)" }}>{r.summary}</p>
                      {r.handled_by && <p style={{ color: "var(--ct-text-muted)" }}>Handled by {r.handled_by}</p>}
                    </div>
                  ),
                },
                {
                  head: "",
                  cell: (r) => (
                    <div className="flex flex-wrap gap-1">
                      <button onClick={() => setOpen(open === r.id ? null : r.id)} className={btn} style={plain}>
                        {open === r.id ? "Hide" : "Conversation"}
                      </button>
                      {r.needs_person && (
                        <button
                          onClick={() => act(`c${r.id}`, () => api.post(`/billing-engine/agent/calls/${r.id}/handled`))}
                          disabled={busy === `c${r.id}`}
                          className={btn}
                          style={strong}
                        >
                          Mark handled
                        </button>
                      )}
                    </div>
                  ),
                },
              ]}
            />
          </Panel>
        )}
      </div>
    </BillingEngineLayout>
  );
}

import { useCallback, useEffect, useState } from "react";
import Layout from "../../components/Layout";
import EnrollmentAgentNav from "../../components/EnrollmentAgentNav";
import EnrollmentTestCall, { Transcript } from "../../components/EnrollmentTestCall";
import { ErrorBox, Loading, Panel, Table } from "../../components/ReportBits";
import api from "../../utils/api";
import { apiErrorMessage } from "../../utils/apiError";

// Calls the enrollment agent answered, and what callers asked for. A request
// waits for a person; deciding it only records the decision.

type Caller = "STAFF" | "CUSTOMER";
interface CallRow {
  id: number;
  customer_id: string;
  caller: Caller;
  purpose: string;
  status: "ACTIVE" | "ENDED";
  outcome: string | null;
  summary: string | null;
  language: string;
  messages: { role: "user" | "assistant"; content: string }[];
  started_at: string;
}
interface RequestRow {
  id: number;
  call_id: number;
  label: string;
  customer_id: string;
  details: string;
  status: "OPEN" | "DONE" | "DECLINED";
  created_at: string;
  decided_by: string | null;
  decided_note: string | null;
}
interface Data {
  calls: CallRow[];
  requests: RequestRow[];
  customers: { customer_id: string; label: string }[];
  purposes: { key: string; label: string }[];
}

const btn = "px-2 py-0.5 rounded-[var(--r-md)] border text-xs whitespace-nowrap disabled:opacity-50";
const plain = { borderColor: "var(--ct-border-default)", color: "var(--ct-text-secondary)" };
const strong = { borderColor: "var(--ct-text-primary)", color: "var(--ct-text-primary)" };
const field = "rounded-[var(--r-md)] border px-2 py-1";
const fieldLook = { borderColor: "var(--ct-border-default)", background: "var(--ct-surface)" };
const muted = { color: "var(--ct-text-muted)" };
const URL = "/enrollment-engine/agent/calls";
const when = (t: string) => <span className="whitespace-nowrap">{t ? new Date(t).toLocaleString() : ""}</span>;

export default function EnrollmentCallsPage() {
  const [data, setData] = useState<Data | null>(null);
  const [customer, setCustomer] = useState("");
  const [caller, setCaller] = useState<Caller>("CUSTOMER");
  const [purpose, setPurpose] = useState("status");
  const [testing, setTesting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<number | null>(null);
  const [busy, setBusy] = useState<number | null>(null);

  const load = useCallback(
    () =>
      api
        .get<Data>(URL)
        .then((r) => {
          setData(r.data);
          setCustomer((c) => c || r.data.customers[0]?.customer_id || "");
        })
        .catch((e) => setError(apiErrorMessage(e, "Could not load the calls"))),
    [],
  );
  useEffect(() => {
    load();
  }, [load]);

  const decide = async (r: RequestRow, done: boolean) => {
    const note = window.prompt(done ? "Done: note (optional)" : "Decline: why? (optional)");
    if (note === null) return;
    setBusy(r.id);
    setError(null);
    try {
      await api.post(`${URL}/requests/${r.id}/decide`, { done, note: note || null });
      await load();
    } catch (e) {
      setError(apiErrorMessage(e, "Could not save"));
    } finally {
      setBusy(null);
    }
  };

  return (
    <Layout title="Enrollment agent calls">
      <EnrollmentAgentNav />
      {error && <ErrorBox msg={error} />}
      {!data && !error && <Loading />}
      {data && (
        <div className="space-y-4">
          <Panel
            title="Test call"
            note="Only DEMO customers, because the conversation goes to outside AI and voice services. The agent says only our own texts and the facts of the enrollment."
          >
            {testing ? (
              <EnrollmentTestCall customerId={customer} caller={caller} purpose={purpose} onEnded={load} />
            ) : (
              <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-xs">
                <label className="flex items-center gap-1.5">
                  Enrollment
                  <select value={customer} onChange={(e) => setCustomer(e.target.value)} className={field} style={fieldLook}>
                    {data.customers.map((c) => (
                      <option key={c.customer_id} value={c.customer_id}>{c.customer_id} ({c.label})</option>
                    ))}
                  </select>
                </label>
                <label className="flex items-center gap-1.5">
                  Caller
                  <select value={caller} onChange={(e) => setCaller(e.target.value as Caller)} className={field} style={fieldLook}>
                    <option value="CUSTOMER">Customer</option>
                    <option value="STAFF">Staff</option>
                  </select>
                </label>
                <label className="flex items-center gap-1.5">
                  Calling about
                  <select value={purpose} onChange={(e) => setPurpose(e.target.value)} className={field} style={fieldLook}>
                    {data.purposes.map((p) => (
                      <option key={p.key} value={p.key}>{p.label}</option>
                    ))}
                  </select>
                </label>
                <button onClick={() => setTesting(true)} disabled={!customer} className={btn} style={strong}>Open the test call</button>
              </div>
            )}
            {testing && (
              <button onClick={() => { setTesting(false); load(); }} className={`${btn} mt-2`} style={plain}>Close</button>
            )}
          </Panel>

          <Panel title="What callers asked for" note="In the caller's own words. Nothing on the enrollment changes until a person makes the change on its own screen.">
            <Table<RequestRow>
              rows={data.requests}
              rowKey={(r) => r.id}
              empty="Nothing asked for yet."
              cols={[
                { head: "Request", cell: (r) => <span className="font-medium whitespace-nowrap">{r.label}</span> },
                { head: "Customer ID", cell: (r) => <span className="whitespace-nowrap">{r.customer_id}</span> },
                { head: "What was said", cell: (r) => <span className="block min-w-[16rem] whitespace-pre-line">{r.details}</span> },
                { head: "When", cell: (r) => when(r.created_at) },
                {
                  head: "Status",
                  cell: (r) =>
                    r.status === "OPEN" ? (
                      <div className="flex gap-1">
                        <button disabled={busy === r.id} onClick={() => decide(r, true)} className={btn} style={strong}>Done</button>
                        <button disabled={busy === r.id} onClick={() => decide(r, false)} className={btn} style={plain}>Decline</button>
                      </div>
                    ) : (
                      <span>
                        {r.status === "DONE" ? "Done" : "Declined"} by {r.decided_by}
                        {r.decided_note && <span className="block" style={muted}>{r.decided_note}</span>}
                      </span>
                    ),
                },
              ]}
            />
          </Panel>

          <Panel title="Calls">
            <Table<CallRow>
              rows={data.calls}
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
                { head: "Caller", cell: (r) => <span>{r.caller === "STAFF" ? "Staff" : "Customer"}<span className="block" style={muted}>{r.purpose}</span></span> },
                { head: "When", cell: (r) => when(r.started_at) },
                {
                  head: "Result",
                  cell: (r) => (
                    <div className="min-w-[16rem]">
                      <p className="font-medium">{r.outcome ?? "Not finished"}</p>
                      <p style={{ color: "var(--ct-text-secondary)" }}>{r.summary}</p>
                    </div>
                  ),
                },
                {
                  head: "",
                  cell: (r) => (
                    <button onClick={() => setOpen(open === r.id ? null : r.id)} className={btn} style={plain}>
                      {open === r.id ? "Hide" : "Conversation"}
                    </button>
                  ),
                },
              ]}
            />
          </Panel>
        </div>
      )}
    </Layout>
  );
}

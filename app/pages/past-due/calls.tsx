import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import PastDueLayout from "../../components/PastDueLayout";
import api from "../../utils/api";
import { apiErrorMessage } from "../../utils/apiError";
import { ErrorBox, Loading, Panel, Table } from "../../components/ReportBits";
import TeachRule from "../../components/TeachRule";
import { OUTCOME, Transcript } from "../../components/TestCall";

// Calls the agent made. The ones a person has to follow up come first.

interface CallRow {
  id: number;
  account_id: number;
  customer_name: string;
  account_number: string;
  step_label: string;
  status: "ACTIVE" | "ENDED";
  outcome: string | null;
  summary: string | null;
  record_result: boolean;
  language: string;
  messages: { role: "user" | "assistant"; content: string }[];
  handoff: string | null;
  needs_person: boolean;
  handled_by: string | null;
  started_at: string;
}

const btn = "px-2 py-0.5 rounded-[var(--r-md)] border text-xs whitespace-nowrap disabled:opacity-50";

export default function CallsPage() {
  const [rows, setRows] = useState<CallRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<number | null>(null);
  const [busy, setBusy] = useState<number | null>(null);

  const load = useCallback(
    () =>
      api
        .get("/collections/agent/calls")
        .then((r) => setRows(r.data.rows))
        .catch((e) => setError(apiErrorMessage(e, "Failed to load the calls"))),
    [],
  );
  useEffect(() => {
    load();
  }, [load]);

  const handled = async (id: number) => {
    setBusy(id);
    setError(null);
    try {
      await api.post(`/collections/agent/calls/${id}/handled`);
      await load();
    } catch (e) {
      setError(apiErrorMessage(e, "Could not save"));
    } finally {
      setBusy(null);
    }
  };

  return (
    <PastDueLayout title="Calls">
      {error && <ErrorBox msg={error} />}
      {!rows && !error && <Loading />}
      {rows && (
        <Panel
          title="Calls the agent made"
          tour="calls"
          note="Only test calls on demo accounts so far: no phone is dialed. Calls a person has to follow up are on top."
        >
          <Table<CallRow>
            rows={rows}
            rowKey={(r) => r.id}
            empty="No calls yet. Start a test call from a demo account's call step on the Today page."
            expand={(r) =>
              open === r.id ? (
                <div className="max-w-3xl">
                  <Transcript lines={r.messages.map((m) => ({ who: m.role === "user" ? "customer" : "agent", text: m.content }))} />
                  <TeachRule />
                </div>
              ) : null
            }
            cols={[
              {
                head: "Customer",
                cell: (r) => (
                  <div className="min-w-[11rem]">
                    <Link href={`/past-due/${r.account_id}`} className="font-medium hover:underline">{r.customer_name}</Link>
                    <p style={{ color: "var(--ct-text-muted)" }}>{r.account_number} · {r.step_label}{r.language !== "English" && ` · ${r.language}`}</p>
                  </div>
                ),
              },
              { head: "When", cell: (r) => <span className="whitespace-nowrap">{new Date(r.started_at).toLocaleString()}</span> },
              {
                head: "Result",
                cell: (r) => (
                  <div className="min-w-[16rem]">
                    <p className="font-medium">
                      {r.outcome ? OUTCOME[r.outcome] ?? r.outcome : "Not finished"}
                      {!r.record_result && <span style={{ color: "var(--ct-text-muted)" }}> · practice, not recorded</span>}
                    </p>
                    <p style={{ color: "var(--ct-text-secondary)" }}>{r.summary}</p>
                    {r.needs_person && r.handoff && <p style={{ color: "var(--amber-light)" }}>For a person: {r.handoff}</p>}
                    {r.handled_by && <p style={{ color: "var(--ct-text-muted)" }}>Handled by {r.handled_by}</p>}
                  </div>
                ),
              },
              {
                head: "",
                cell: (r) => (
                  <div className="flex flex-wrap gap-1">
                    <button onClick={() => setOpen(open === r.id ? null : r.id)} className={btn} style={{ borderColor: "var(--ct-border-default)", color: "var(--ct-text-secondary)" }}>
                      {open === r.id ? "Hide" : "Conversation"}
                    </button>
                    {r.needs_person && (
                      <button onClick={() => handled(r.id)} disabled={busy === r.id} className={btn} style={{ borderColor: "var(--ct-text-primary)", color: "var(--ct-text-primary)" }}>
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
    </PastDueLayout>
  );
}

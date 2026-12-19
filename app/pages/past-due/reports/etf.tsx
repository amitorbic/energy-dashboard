import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import PastDueLayout from "../../../components/PastDueLayout";
import api from "../../../utils/api";
import { apiErrorMessage } from "../../../utils/apiError";
import { ErrorBox, Loading, Panel, Stats, Table, label, money } from "../../../components/ReportBits";

interface EtfRow {
  id: number;
  customer_name: string;
  account_number: string;
  esiid: string;
  track: string;
  stage: string;
  usage_balance: number;
  days_overdue: number;
  broker_name: string | null;
  etf_original: number;
  etf_current: number;
  etf_collected: number;
  etf_status: string;
  contract_end_date: string | null;
  months_remaining: number | null;
}
interface EtfReport {
  count: number;
  total_etf: number;
  negotiating: number;
  rows: EtfRow[];
}

type Action = "NEGOTIATING" | "WAIVED" | "COLLECTED";
const ACTIONS: { key: Action; text: string }[] = [
  { key: "NEGOTIATING", text: "Negotiating" },
  { key: "COLLECTED", text: "Collected" },
  { key: "WAIVED", text: "Waive" },
];

function ActionForm({ row, action, onDone, onCancel }: { row: EtfRow; action: Action; onDone: () => void; onCancel: () => void }) {
  const [note, setNote] = useState("");
  const [amount, setAmount] = useState(String(row.etf_current ?? ""));
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const needsNote = action === "WAIVED";

  const submit = async () => {
    if (needsNote && !note.trim()) return setErr("Say why the ETF is waived.");
    setBusy(true);
    setErr(null);
    const params = new URLSearchParams({ new_status: action });
    if (note.trim()) params.set("notes", note.trim());
    if (action === "COLLECTED" && amount) params.set("amount", amount);
    try {
      await api.patch(`/collections/accounts/${row.id}/etf?${params}`);
      onDone();
    } catch (e) {
      setErr(apiErrorMessage(e, "Could not update the ETF"));
      setBusy(false);
    }
  };

  return (
    <div className="flex flex-wrap items-center gap-2 py-2">
      <span className="text-xs font-medium" style={{ color: "var(--ct-text-secondary)" }}>
        {action === "WAIVED" ? "Waive this ETF" : action === "COLLECTED" ? "Mark collected" : "Mark negotiating"}:
      </span>
      {action === "COLLECTED" && (
        <input
          type="number"
          step="0.01"
          min="0"
          value={amount}
          onChange={(e) => setAmount(e.target.value)}
          className="w-28 rounded-[var(--r-md)] border px-2 py-1 text-xs"
          style={{ borderColor: "var(--ct-border-default)", background: "var(--ct-surface)", color: "var(--ct-text-primary)" }}
          aria-label="Amount collected"
        />
      )}
      <input
        value={note}
        onChange={(e) => setNote(e.target.value)}
        placeholder={needsNote ? "Reason (required)" : "Note (optional)"}
        className="flex-1 min-w-[12rem] rounded-[var(--r-md)] border px-2 py-1 text-xs"
        style={{ borderColor: "var(--ct-border-default)", background: "var(--ct-surface)", color: "var(--ct-text-primary)" }}
      />
      <button
        onClick={submit}
        disabled={busy}
        className="px-3 py-1 rounded-[var(--r-md)] text-xs font-medium disabled:opacity-50"
        style={{ background: "var(--ct-text-primary)", color: "var(--ct-surface)" }}
      >
        {busy ? "Saving…" : "Confirm"}
      </button>
      <button onClick={onCancel} className="px-2 py-1 text-xs" style={{ color: "var(--ct-text-muted)" }}>
        Cancel
      </button>
      {err && <span className="w-full text-xs" style={{ color: "var(--danger-light)" }}>{err}</span>}
    </div>
  );
}

export default function EtfOpenPage() {
  const [data, setData] = useState<EtfReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<{ id: number; action: Action } | null>(null);

  const load = useCallback(() => {
    api
      .get("/collections/reports/etf-open")
      .then((r) => setData(r.data))
      .catch((e) => setError(apiErrorMessage(e, "Failed to load open ETFs")));
  }, []);
  useEffect(load, [load]);

  return (
    <PastDueLayout title="ETF Open">
      {error && <ErrorBox msg={error} />}
      {!data && !error && <Loading />}
      {data && (
        <>
          <Stats
            items={[
              { label: "Open ETFs", value: data.count, tone: data.count ? "var(--amber-light)" : "var(--ct-text-muted)" },
              { label: "ETF owed", value: money(data.total_etf, 2) },
              { label: "In negotiation", value: data.negotiating },
              {
                label: "Usage also owed",
                value: money(data.rows.reduce((a, r) => a + (r.usage_balance || 0), 0), 2),
              },
            ]}
          />
          <Panel
            title="Open early-termination fees"
            note="An ETF opens when an AR sheet carries an ETF amount for the account. Waived or collected ETFs leave this list."
          >
            {data.rows.length === 0 ? (
              <p className="py-6 text-center text-sm" style={{ color: "var(--ct-text-muted)" }}>
                No open ETFs. The weekly iSigma AR sheet has no ETF column; ETFs show here once a sheet with an ETF
                amount column is imported.
              </p>
            ) : (
              <Table<EtfRow>
                cols={[
                  {
                    head: "Customer",
                    cell: (r) => (
                      <div>
                        <Link href={`/past-due/${r.id}`} className="font-medium hover:underline">
                          {r.customer_name || r.account_number}
                        </Link>
                        <p style={{ color: "var(--ct-text-muted)" }}>{r.account_number}</p>
                        {open?.id === r.id && (
                          <ActionForm
                            row={r}
                            action={open.action}
                            onCancel={() => setOpen(null)}
                            onDone={() => {
                              setOpen(null);
                              load();
                            }}
                          />
                        )}
                      </div>
                    ),
                  },
                  { head: "Track", cell: (r) => label(r.track) },
                  { head: "Status", cell: (r) => label(r.etf_status) },
                  { head: "ETF", right: true, cell: (r) => <b>{money(r.etf_current, 2)}</b> },
                  { head: "Usage owed", right: true, cell: (r) => money(r.usage_balance, 2) },
                  { head: "Days late", right: true, cell: (r) => r.days_overdue },
                  { head: "Broker", cell: (r) => r.broker_name ?? "—" },
                  {
                    head: "Update",
                    cell: (r) => (
                      <div className="flex gap-1">
                        {ACTIONS.filter((a) => a.key !== r.etf_status).map((a) => (
                          <button
                            key={a.key}
                            onClick={() => setOpen({ id: r.id, action: a.key })}
                            className="px-2 py-0.5 rounded-[var(--r-md)] border text-xs"
                            style={{ borderColor: "var(--ct-border-default)", color: "var(--ct-text-secondary)" }}
                          >
                            {a.text}
                          </button>
                        ))}
                      </div>
                    ),
                  },
                ]}
                rows={data.rows}
                rowKey={(r) => r.id}
              />
            )}
          </Panel>
        </>
      )}
    </PastDueLayout>
  );
}

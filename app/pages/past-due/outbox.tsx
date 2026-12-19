import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import PastDueLayout from "../../components/PastDueLayout";
import api from "../../utils/api";
import { apiErrorMessage } from "../../utils/apiError";
import { ErrorBox, Loading, Panel, Stats, Table, money } from "../../components/ReportBits";
import { Badge, DraftEditor, OutboxItem, STATUS_TEXT, btnStyle } from "../../components/LetterBits";

// Letters the agent drafted. Review, edit, release or discard them here.
// Released letters stay in this local outbox: nothing is emailed.

type Status = OutboxItem["status"];
const TABS: Status[] = ["NEEDS_REVIEW", "SENT_LOCAL", "DISCARDED"];

export default function OutboxPage() {
  const [tab, setTab] = useState<Status>("NEEDS_REVIEW");
  const [data, setData] = useState<{ rows: OutboxItem[]; counts: Record<string, number>; is_manager: boolean } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<number | null>(null);

  const load = useCallback(
    () =>
      api
        .get("/collections/agent/outbox", { params: { status: tab } })
        .then((r) => setData(r.data))
        .catch((e) => setError(apiErrorMessage(e, "Failed to load the outbox"))),
    [tab],
  );
  useEffect(() => {
    load();
  }, [load]);

  const rows = data?.rows ?? [];
  const count = (s: Status) => data?.counts[s] ?? 0;

  return (
    <PastDueLayout title="Outbox">
      <div
        className="mb-4 rounded-[var(--r-lg)] border px-4 py-3 text-xs"
        style={{ borderColor: "var(--ct-border-default)", color: "var(--ct-text-secondary)" }}
      >
        <b>Local outbox — nothing is emailed.</b> Released letters are recorded on the account and move it to its next
        step, but no mail connection exists yet. Disconnection notices are created here when a DNP review is approved.
        {data && !data.is_manager && " You are not a manager: letters marked “Manager approves” wait for one."}
      </div>
      {error && <ErrorBox msg={error} />}
      {!data && !error && <Loading />}
      {data && (
        <>
          <Stats
            items={[
              { label: "Needs review", value: count("NEEDS_REVIEW") },
              { label: "In outbox", value: count("SENT_LOCAL") },
              { label: "Discarded", value: count("DISCARDED") },
              {
                label: "Blocked by a check",
                value: tab === "NEEDS_REVIEW" ? rows.filter((r) => r.blocked).length : "—",
                tone: rows.some((r) => r.blocked) && tab === "NEEDS_REVIEW" ? "var(--danger-light)" : undefined,
              },
            ]}
          />
          <Panel title="Letters" note="Newest first. Open a letter to read, edit, release or discard it.">
            <div data-tour="outbox-tabs" className="flex gap-2 mb-3">
              {TABS.map((t) => (
                <button
                  key={t}
                  onClick={() => { setTab(t); setOpen(null); }}
                  className="px-3 py-1 rounded-[var(--r-md)] border text-xs font-medium"
                  style={tab === t ? { background: "var(--ct-text-primary)", color: "var(--ct-surface)", borderColor: "var(--ct-text-primary)" } : btnStyle}
                >
                  {STATUS_TEXT[t]} ({count(t)})
                </button>
              ))}
            </div>
            <Table<OutboxItem>
              empty={tab === "NEEDS_REVIEW" ? "Nothing waiting for review." : "Nothing here."}
              rows={rows}
              rowKey={(r) => r.id}
              cols={[
                {
                  head: "Letter",
                  cell: (r) => (
                    <div className="min-w-[14rem]">
                      <p className="font-medium flex flex-wrap items-center gap-1">
                        {r.template_name}
                        {r.needs_manager && <Badge text="Manager approves" tone="var(--amber-light)" />}
                        {r.blocked && r.status === "NEEDS_REVIEW" && <Badge text="Blocked" tone="var(--danger-light)" />}
                      </p>
                      <p style={{ color: "var(--ct-text-muted)" }}>
                        #{r.id} · {r.channel === "LETTER" ? "Letter" : "Email"} to {r.audience === "BROKER" ? "broker" : "customer"}
                        {r.step_key ? ` · step ${r.step_key}` : ""}
                      </p>
                      {open === r.id && (
                        <div className="mt-2">
                          <DraftEditor id={r.id} isManager={data.is_manager} onChanged={(it) => { if (it.status !== tab) load(); }} />
                        </div>
                      )}
                    </div>
                  ),
                },
                {
                  head: "Customer",
                  cell: (r) => (
                    <div>
                      <Link href={`/past-due/${r.account_id}`} className="font-medium hover:underline">
                        {r.customer_name || r.account_number}
                      </Link>
                      <p style={{ color: "var(--ct-text-muted)" }}>{r.account_number}</p>
                    </div>
                  ),
                },
                { head: "Owed", right: true, cell: (r) => money(r.total_due, 2) },
                {
                  head: "When",
                  cell: (r) => (
                    <span style={{ color: "var(--ct-text-muted)" }}>
                      {new Date((r.reviewed_at ?? r.created_at) + "Z").toLocaleString()}
                      <br />
                      {r.reviewed_by ?? r.created_by}
                    </span>
                  ),
                },
                {
                  head: "",
                  cell: (r) => (
                    <button onClick={() => setOpen(open === r.id ? null : r.id)} className="px-2 py-0.5 rounded-[var(--r-md)] border text-xs" style={btnStyle}>
                      {open === r.id ? "Close" : r.status === "NEEDS_REVIEW" ? "Review" : "View"}
                    </button>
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

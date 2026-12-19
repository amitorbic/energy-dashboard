import { useEffect, useState } from "react";
import { useRouter } from "next/router";
import PastDueLayout from "../../../components/PastDueLayout";
import api from "../../../utils/api";
import { apiErrorMessage } from "../../../utils/apiError";
import { ErrorBox, Loading, Panel, Stats, Table, label, money, pct } from "../../../components/ReportBits";

interface Totals {
  accounts: number;
  at_risk: number;
  usage_due: number;
  etf_due: number;
  annual_revenue: number;
  no_payment_on_file: number;
}
interface TierRow { track: string; tier: string; accounts: number; at_risk: number; annual_revenue: number; avg_days: number }
interface BrokerRow { broker: string; accounts: number; at_risk: number; annual_revenue: number; high_risk: number }
interface SegmentRow { segment: string; accounts: number; at_risk: number; annual_revenue: number }
interface TopRow {
  id: number;
  customer_name: string;
  account_number: string;
  track: string;
  stage: string;
  tier: string;
  days_overdue: number;
  total_due: number;
  last_payment_amount: number | null;
  broker_name: string | null;
}
interface Exposure {
  totals: Totals;
  by_tier: TierRow[];
  by_broker: BrokerRow[];
  by_segment: SegmentRow[];
  top_accounts: TopRow[];
}

const TIER_COLOR: Record<string, string> = {
  CRITICAL: "var(--danger-light)",
  HIGH: "var(--danger-light)",
  MEDIUM: "var(--amber-light)",
  LOW: "var(--ct-text-secondary)",
};

function Tier({ t }: { t: string }) {
  return (
    <span className="font-medium" style={{ color: TIER_COLOR[t] ?? "var(--ct-text-secondary)" }}>
      {label(t)}
    </span>
  );
}

export default function ExposurePage() {
  const router = useRouter();
  const [data, setData] = useState<Exposure | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .get("/collections/reports/exposure")
      .then((r) => setData(r.data))
      .catch((e) => setError(apiErrorMessage(e, "Failed to load the exposure report")));
  }, []);

  const t = data?.totals;
  const highRisk = data?.by_tier.filter((r) => r.tier === "CRITICAL" || r.tier === "HIGH") ?? [];
  const highRiskRevenue = highRisk.reduce((a, r) => a + r.annual_revenue, 0);

  return (
    <PastDueLayout title="ARR Exposure">
      {error && <ErrorBox msg={error} />}
      {!data && !error && <Loading />}
      {data && t && (
        <>
          <p className="text-xs mb-3" style={{ color: "var(--ct-text-muted)" }}>
            Open past-due accounts only. <b>Yearly revenue</b> is an estimate: the customer’s last payment × 12, because the AR
            sheet has no monthly bill
            {t.no_payment_on_file > 0 ? ` (${t.no_payment_on_file} accounts with no payment on file count as $0)` : ""}.
          </p>
          <Stats
            items={[
              { label: "Balance at risk", value: money(t.at_risk), tone: "var(--danger-light)" },
              { label: "Yearly revenue of these customers", value: money(t.annual_revenue) },
              { label: "Yearly revenue on high-risk accounts", value: money(highRiskRevenue), tone: highRiskRevenue > 0 ? "var(--danger-light)" : undefined },
              { label: "Of which ETF", value: money(t.etf_due) },
            ]}
          />

          <Panel title="By track and risk tier">
            <Table<TierRow>
              cols={[
                { head: "Track", cell: (r) => label(r.track) },
                { head: "Tier", cell: (r) => <Tier t={r.tier} /> },
                { head: "Accounts", right: true, cell: (r) => r.accounts.toLocaleString() },
                { head: "Balance at risk", right: true, cell: (r) => money(r.at_risk) },
                { head: "Share", right: true, cell: (r) => pct(r.at_risk, t.at_risk) },
                { head: "Yearly revenue", right: true, cell: (r) => money(r.annual_revenue) },
                { head: "Avg days late", right: true, cell: (r) => Math.round(r.avg_days ?? 0) },
              ]}
              rows={data.by_tier}
              rowKey={(r) => `${r.track}-${r.tier}`}
              foot={["Total", "", t.accounts.toLocaleString(), money(t.at_risk), "100%", money(t.annual_revenue), ""]}
            />
          </Panel>

          <div className="grid gap-5 xl:grid-cols-2">
            <Panel title="By customer type">
              <Table<SegmentRow>
                cols={[
                  { head: "Customer type", cell: (r) => label(r.segment) },
                  { head: "Accounts", right: true, cell: (r) => r.accounts.toLocaleString() },
                  { head: "Balance at risk", right: true, cell: (r) => money(r.at_risk) },
                  { head: "Yearly revenue", right: true, cell: (r) => money(r.annual_revenue) },
                ]}
                rows={data.by_segment}
                rowKey={(r) => r.segment}
              />
            </Panel>
            <Panel title="By broker" note="Top 25 by balance at risk.">
              <Table<BrokerRow>
                cols={[
                  { head: "Broker", cell: (r) => r.broker },
                  { head: "Accounts", right: true, cell: (r) => r.accounts.toLocaleString() },
                  { head: "High risk", right: true, cell: (r) => r.high_risk || "—" },
                  { head: "Balance at risk", right: true, cell: (r) => money(r.at_risk) },
                  { head: "Yearly revenue", right: true, cell: (r) => money(r.annual_revenue) },
                ]}
                rows={data.by_broker}
                rowKey={(r) => r.broker}
              />
            </Panel>
          </div>

          <Panel title="Largest balances" note="Top 20. Click a row to open the account.">
            <Table<TopRow>
              cols={[
                { head: "Customer", cell: (r) => r.customer_name || r.account_number },
                { head: "Account", cell: (r) => r.account_number },
                { head: "Track", cell: (r) => label(r.track) },
                { head: "Tier", cell: (r) => <Tier t={r.tier} /> },
                { head: "Days late", right: true, cell: (r) => r.days_overdue },
                { head: "Balance", right: true, cell: (r) => money(r.total_due, 2) },
                { head: "Last payment", right: true, cell: (r) => (r.last_payment_amount ? money(r.last_payment_amount, 2) : "—") },
                { head: "Broker", cell: (r) => r.broker_name ?? "—" },
              ]}
              rows={data.top_accounts}
              rowKey={(r) => r.id}
              onRow={(r) => router.push(`/past-due/${r.id}`)}
              empty="No open accounts."
            />
          </Panel>
        </>
      )}
    </PastDueLayout>
  );
}

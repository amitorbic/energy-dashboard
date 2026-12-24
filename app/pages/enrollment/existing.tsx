import { useState } from "react";
import Link from "next/link";
import Layout from "../../components/Layout";
import api from "../../utils/api";

interface Report {
  meters: number;
  already_enrolled: number;
  contracts_without_esi: number;
  to_create: number;
  new_customer_ids: number;
  kept_customer_ids: number;
  default_contracts: number;
  default_rate: string;
  default_years: number;
  warnings: Record<string, number>;
  blocked: number;
  blocked_list: { esi_id: string; reason: string }[];
}

const WARNINGS: Record<string, string> = {
  ended: "All contracts have ended",
  no_rate: "Contract has no rate",
  no_end_date: "Contract has no end date",
  no_county: "No county",
  unknown_bill_mode: "Bill delivery choice not recognized (billing will stop until fixed)",
  sub_without_master: "Marked Sub, but not linked to a master account",
};

function EnrollmentNav() {
  const links = [
    { label: "Pending Enrollment", href: "/enrollment" },
    { label: "Batch History", href: "/enrollment/batches" },
    { label: "ERCOT Responses", href: "/enrollment/ercot" },
    { label: "Existing Customers", href: "/enrollment/existing" },
    { label: "Master Accounts", href: "/enrollment/masters" },
    { label: "Agent", href: "/enrollment/agent" },
  ];
  return (
    <div className="flex gap-1 border-b mb-5" style={{ borderColor: "var(--ct-border-default)" }}>
      {links.map((l) => (
        <Link
          key={l.href}
          href={l.href}
          className="px-4 py-2 text-sm font-medium rounded-t transition-colors -mb-px"
          style={
            l.href === "/enrollment/existing"
              ? { background: "var(--ct-surface)", borderLeft: "1px solid var(--ct-border-default)", borderRight: "1px solid var(--ct-border-default)", borderTop: "1px solid var(--ct-border-default)", borderBottom: "1px solid var(--ct-surface)", color: "var(--accent-light)" }
              : { color: "var(--ct-text-muted)" }
          }
        >
          {l.label}
        </Link>
      ))}
    </div>
  );
}

const card = { background: "var(--ct-surface)", borderColor: "var(--ct-border-default)" };

function Rows({ title, rows }: { title: string; rows: [string, number][] }) {
  return (
    <div className="rounded-[var(--r-lg)] border p-4" style={card}>
      <h2 className="text-sm font-semibold mb-2" style={{ color: "var(--ct-text-primary)" }}>{title}</h2>
      <dl className="text-sm space-y-1" style={{ color: "var(--ct-text-secondary)" }}>
        {rows.map(([label, n]) => (
          <div key={label} className="flex justify-between gap-4">
            <dt>{label}</dt>
            <dd className="tabular-nums font-medium">{n.toLocaleString()}</dd>
          </div>
        ))}
      </dl>
    </div>
  );
}

export default function ExistingCustomersPage() {
  const [report, setReport] = useState<Report | null>(null);
  const [busy, setBusy] = useState<"check" | "load" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);

  async function check() {
    setBusy("check");
    setError(null);
    setDone(null);
    setReport(null);
    try {
      setReport((await api.get("/enrollment-engine/existing-customers/check")).data);
    } catch (e: any) {
      setError(e?.response?.data?.detail || "The check failed");
    } finally {
      setBusy(null);
    }
  }

  async function load() {
    if (!report) return;
    if (!window.confirm(
      `Enroll ${report.to_create.toLocaleString()} existing customers and add ` +
      `${report.default_contracts.toLocaleString()} default contracts at $${report.default_rate} per kWh?`
    )) return;
    setBusy("load");
    setError(null);
    try {
      const { data } = await api.post("/enrollment-engine/existing-customers/load", { expected: report.to_create });
      setReport(null);
      setDone(`${data.created.toLocaleString()} customers enrolled, ${data.default_contracts.toLocaleString()} default contracts added, ${data.blocked.toLocaleString()} left out.`);
    } catch (e: any) {
      setError(e?.response?.data?.detail || "The load failed. Nothing was saved");
    } finally {
      setBusy(null);
    }
  }

  const btn = "px-4 py-1.5 text-sm font-medium rounded-[var(--r-md)] disabled:opacity-50 transition-colors";
  const primary = { background: "var(--accent-light)", color: "var(--accent-light-on-solid)" };
  const secondary = { border: "1px solid var(--ct-border-default)", color: "var(--ct-text-primary)" };

  return (
    <Layout title="Existing Customers">
      <div className="space-y-4">
        <EnrollmentNav />
        <div className="rounded-[var(--r-lg)] border p-4 flex flex-wrap items-center justify-between gap-4" style={card}>
          <p className="text-sm max-w-2xl" style={{ color: "var(--ct-text-secondary)" }}>
            Customers who have active contracts but were never enrolled here get an enrollment record, a customer ID and a
            default contract. The check only counts and lists problems; it saves nothing.
          </p>
          <button onClick={check} disabled={!!busy} className={btn} style={report ? secondary : primary}>
            {busy === "check" ? "Checking…" : report ? "Check again" : "Run check"}
          </button>
        </div>

        {error && (
          <div className="text-sm px-4 py-2 rounded-[var(--r-md)]" style={{ background: "var(--danger-light-tint)", color: "var(--danger-light)" }}>{error}</div>
        )}
        {done && (
          <div className="text-sm px-4 py-2 rounded-[var(--r-md)]" style={{ background: "var(--success-light-tint)", color: "var(--success-light)" }}>{done}</div>
        )}

        {report && (
          <>
            <div className="grid gap-4 md:grid-cols-2">
              <Rows
                title="What the load will do"
                rows={[
                  ["ESI IDs with active contracts", report.meters],
                  ["Already enrolled", report.already_enrolled],
                  ["Customers to enroll", report.to_create],
                  ["New customer IDs", report.new_customer_ids],
                  ["Customer IDs kept", report.kept_customer_ids],
                  [`Default contracts to add ($${report.default_rate}, ${report.default_years} years)`, report.default_contracts],
                  ["Left out (listed below)", report.blocked],
                ]}
              />
              <Rows
                title="Will be enrolled, but needs a look"
                rows={[
                  ...Object.entries(WARNINGS).map(([k, label]): [string, number] => [label, report.warnings[k] || 0]),
                  ["Active contracts without an ESI ID (not enrolled)", report.contracts_without_esi],
                ]}
              />
            </div>
            {(report.warnings.ended || 0) > 0 && (
              <div className="text-sm px-4 py-2 rounded-[var(--r-md)]" style={{ background: "var(--amber-light-tint)", color: "var(--amber-light)" }}>
                No contract is running today for {report.warnings.ended.toLocaleString()} of these customers. After the load, their usage bills at the default rate.
              </div>
            )}
            {report.blocked_list.length > 0 && (
              <div className="rounded-[var(--r-lg)] border p-4" style={card}>
                <h2 className="text-sm font-semibold mb-2" style={{ color: "var(--ct-text-primary)" }}>Left out until fixed</h2>
                <ul className="text-xs space-y-1" style={{ color: "var(--ct-text-secondary)" }}>
                  {report.blocked_list.map((b) => (
                    <li key={b.esi_id}><span className="font-mono">{b.esi_id}</span>: {b.reason}</li>
                  ))}
                </ul>
                {report.blocked > report.blocked_list.length && (
                  <p className="text-xs mt-2" style={{ color: "var(--ct-text-muted)" }}>First {report.blocked_list.length} of {report.blocked} shown.</p>
                )}
              </div>
            )}
            {report.to_create > 0 && (
              <button onClick={load} disabled={!!busy} className={btn} style={primary}>
                {busy === "load" ? "Loading…" : `Enroll ${report.to_create.toLocaleString()} customers`}
              </button>
            )}
          </>
        )}
      </div>
    </Layout>
  );
}

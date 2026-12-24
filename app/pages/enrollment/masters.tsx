import { useRef, useState } from "react";
import Link from "next/link";
import Layout from "../../components/Layout";
import api from "../../utils/api";
import { apiErrorMessage } from "../../utils/apiError";

interface Report {
  rows: number;
  untouched: number;
  already_set: number;
  masters: number;
  subs: number;
  to_change: number;
  moved: number;
  due_days_differ: number;
  problems: number;
  problem_list: { line: number; esi_id: string; reason: string }[];
}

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
            l.href === "/enrollment/masters"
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

const UPLOAD = { headers: { "Content-Type": "multipart/form-data" } };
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

export default function MasterAccountsPage() {
  const [file, setFile] = useState<File | null>(null);
  const [report, setReport] = useState<Report | null>(null);
  const [busy, setBusy] = useState<"check" | "save" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const picker = useRef<HTMLInputElement>(null);

  function pick(f: File | null) {
    setFile(f);
    setReport(null);
    setError(null);
    setDone(null);
  }

  async function check() {
    if (!file) return;
    setBusy("check");
    setError(null);
    setDone(null);
    setReport(null);
    try {
      const form = new FormData();
      form.append("file", file);
      setReport((await api.post("/enrollment-engine/masters/check", form, UPLOAD)).data);
    } catch (e: any) {
      setError(apiErrorMessage(e, "The check failed. If the file was changed, choose it again"));
    } finally {
      setBusy(null);
    }
  }

  async function save() {
    if (!file || !report) return;
    if (!window.confirm(`Mark ${report.masters.toLocaleString()} master accounts and link ${report.subs.toLocaleString()} sub accounts?`)) return;
    setBusy("save");
    setError(null);
    try {
      const form = new FormData();
      form.append("file", file);
      form.append("expected", String(report.to_change));
      const { data } = await api.post("/enrollment-engine/masters/save", form, UPLOAD);
      pick(null);
      if (picker.current) picker.current.value = "";
      setDone(`${data.masters.toLocaleString()} masters marked, ${data.subs.toLocaleString()} subs linked, ${data.problems.toLocaleString()} rows left out.`);
    } catch (e: any) {
      setError(apiErrorMessage(e, "Saving failed. Nothing was saved"));
    } finally {
      setBusy(null);
    }
  }

  const btn = "px-4 py-1.5 text-sm font-medium rounded-[var(--r-md)] disabled:opacity-50 transition-colors";
  const primary = { background: "var(--accent-light)", color: "var(--accent-light-on-solid)" };
  const secondary = { border: "1px solid var(--ct-border-default)", color: "var(--ct-text-primary)" };

  return (
    <Layout title="Master Accounts">
      <div className="space-y-4">
        <EnrollmentNav />
        <div className="rounded-[var(--r-lg)] border p-4 space-y-3" style={card}>
          <p className="text-sm max-w-3xl" style={{ color: "var(--ct-text-secondary)" }}>
            Upload a MassRoll sheet with <b>Cust_Type</b> filled in: Master, or Sub with its master&apos;s customer ID in{" "}
            <b>Master_Id</b> (or billto_cust_id). Rows are matched by Premise_ID. Blank and StandAlone rows change nothing.
            The check saves nothing.
          </p>
          <div className="flex flex-wrap items-center gap-3">
            <input
              ref={picker}
              type="file"
              accept=".xlsx"
              aria-label="MassRoll sheet"
              disabled={!!busy}
              onChange={(e) => pick(e.target.files?.[0] || null)}
              className="text-sm"
              style={{ color: "var(--ct-text-secondary)" }}
            />
            <button onClick={check} disabled={!file || !!busy} className={btn} style={report ? secondary : primary}>
              {busy === "check" ? "Checking…" : report ? "Check again" : "Check sheet"}
            </button>
          </div>
        </div>

        {error && (
          <div role="alert" className="text-sm px-4 py-2 rounded-[var(--r-md)]" style={{ background: "var(--danger-light-tint)", color: "var(--danger-light)" }}>{error}</div>
        )}
        {done && (
          <div role="status" className="text-sm px-4 py-2 rounded-[var(--r-md)]" style={{ background: "var(--success-light-tint)", color: "var(--success-light)" }}>{done}</div>
        )}

        {report && (
          <>
            <div className="grid gap-4 md:grid-cols-2">
              <Rows
                title="What saving will do"
                rows={[
                  ["Accounts to mark as Master", report.masters],
                  ["Accounts to link as Sub", report.subs],
                  ["Already set this way", report.already_set],
                ]}
              />
              <Rows
                title="Needs a look"
                rows={[
                  ["Subs that move from another master", report.moved],
                  ["Subs with other due days than their master (kept)", report.due_days_differ],
                  ["Rows with a problem (left out)", report.problems],
                  ["Blank or StandAlone rows", report.untouched],
                ]}
              />
            </div>
            {report.problem_list.length > 0 && (
              <div className="rounded-[var(--r-lg)] border p-4" style={card}>
                <h2 className="text-sm font-semibold mb-2" style={{ color: "var(--ct-text-primary)" }}>Left out until fixed in the sheet</h2>
                <ul className="text-xs space-y-1" style={{ color: "var(--ct-text-secondary)" }}>
                  {report.problem_list.map((p, i) => (
                    <li key={i}>Line {p.line}, <span className="font-mono">{p.esi_id}</span>: {p.reason}</li>
                  ))}
                </ul>
                {report.problems > report.problem_list.length && (
                  <p className="text-xs mt-2" style={{ color: "var(--ct-text-muted)" }}>First {report.problem_list.length} of {report.problems} shown.</p>
                )}
              </div>
            )}
            {report.to_change > 0 && (
              <button onClick={save} disabled={!!busy} className={btn} style={primary}>
                {busy === "save" ? "Saving…" : `Save ${report.to_change.toLocaleString()} accounts`}
              </button>
            )}
          </>
        )}
      </div>
    </Layout>
  );
}

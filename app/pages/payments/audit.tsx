// The payment audit: every payment and adjustment against the ledger, and what is left lying.
// It changes no payment. A finding someone looked at is marked with a note and opens again when its facts change.
import Link from "next/link";
import { useRouter } from "next/router";
import { useCallback, useEffect, useState } from "react";
import Layout from "../../components/Layout";
import {
  Field, Notice, PaymentTabs, ReasonDialog, day, errorText, inputClass, inputStyle, money, muted, plainButton, plainButtonStyle,
} from "../../components/PaymentParts";
import api from "../../utils/api";
import { isAdmin } from "../../utils/auth";

interface Check { key: string; label: string; kind: "WRONG" | "CHECK"; link: string; open: number; looked_at: number; amount: number; off: boolean }
interface Finding {
  ref: string; fingerprint: string; customer_id: string | null; amount: number | null; on_date: string | null; what: string;
  expected: string | null; found: string | null; note: string | null; done_by: string | null; done_at: string | null; changed_since: boolean;
}
interface Kind { name: string; count: number; debit: number; credit: number; net: number }
interface Summary {
  groups: { group: string; count: number; net: number; kinds: Kind[] }[]; count: number; debit: number; credit: number; net: number;
  people: { actor: string; action: string; n: number }[];
}

const PAGE = 200;
const box = "rounded-[var(--r-lg)] border overflow-x-auto";
const boxStyle = { background: "var(--ct-surface)", borderColor: "var(--ct-border-default)" };
const line = { borderColor: "var(--ct-border-subtle)" };
const th = "px-3 py-2 text-left text-xs font-medium whitespace-nowrap";
const td = "px-3 py-2 align-top";
const head = "text-sm font-semibold mb-2";
const strong = { color: "var(--ct-text-primary)" };
const local = (d: Date) => d.toLocaleDateString("en-CA");   // YYYY-MM-DD, local day

function Findings({ check, onChanged }: { check: Check; onChanged: () => void }) {
  const [show, setShow] = useState<"open" | "looked_at">("open");
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState<{ total: number; results: Finding[] } | null>(null);
  const [error, setError] = useState("");
  const [turn, setTurn] = useState(0);
  const [marking, setMarking] = useState<Finding | null>(null);

  useEffect(() => {
    let old = false;
    api.get("/payments/audit/findings", { params: { check: check.key, show, limit: PAGE, offset } })
      .then(({ data }) => { if (!old) { setData(data); setError(""); } })
      .catch((e) => { if (!old) setError(errorText(e)); });
    return () => { old = true; };
  }, [check.key, show, offset, turn]);

  const changed = () => { setOffset(0); setTurn((t) => t + 1); onChanged(); };
  const reopen = async (f: Finding) => {
    try {
      await api.delete("/payments/audit/marks", { params: { ref: f.ref } });
      changed();
    } catch (e) {
      setError(errorText(e));
    }
  };

  return (
    <div className="mb-8">
      <div className="flex flex-wrap items-center gap-3 mb-2">
        <h2 className="text-sm font-semibold" style={strong}>{check.label}</h2>
        {(["open", "looked_at"] as const).map((k) => (
          <button key={k} aria-pressed={show === k} onClick={() => { setShow(k); setOffset(0); setData(null); }}
            className="px-3 py-1 text-sm rounded-[var(--r-sm)]"
            style={show === k ? { background: "var(--accent-light-tint)", color: "var(--accent-light)" } : muted}>
            {k === "open" ? `Open (${check.open})` : `Looked at (${check.looked_at})`}
          </button>
        ))}
        <Link href={check.link} className="text-sm hover:underline ml-auto" style={{ color: "var(--accent-light)" }}>Go to the list</Link>
      </div>
      {error && <Notice kind="bad">{error}</Notice>}
      {!data && !error && <p className="text-sm" style={muted}>Loading...</p>}
      {data && data.total === 0 && <p className="text-sm" style={muted}>{show === "open" ? "Nothing open." : "Nothing looked at yet."}</p>}
      {data && data.total > 0 && (
        <div className={box} style={boxStyle}>
          <table className="w-full text-sm">
            <thead><tr style={muted}>{["What", "Customer ID", "Date", "Amount", "Should be", "Is", ""].map((h, i) => <th key={i} className={th}>{h}</th>)}</tr></thead>
            <tbody>
              {data.results.map((f) => (
                <tr key={f.ref} className="border-t" style={line}>
                  <td className={td}>{f.what}{f.changed_since && <p className="text-xs" style={muted}>looked at before, changed since</p>}</td>
                  <td className={td}>{f.customer_id || "—"}</td>
                  <td className={`${td} whitespace-nowrap`}>{f.on_date ? day(f.on_date) : "—"}</td>
                  <td className={`${td} whitespace-nowrap`}>{f.amount == null ? "—" : money(f.amount)}</td>
                  <td className={td}>{f.expected}</td>
                  <td className={td}>{f.found}{f.note && <p className="text-xs" style={muted}>{f.done_by}, {day(f.done_at)}: {f.note}</p>}</td>
                  <td className={`${td} text-right whitespace-nowrap`}>
                    {show === "open"
                      ? <button onClick={() => setMarking(f)} className={plainButton} style={plainButtonStyle}>Looked at</button>
                      : isAdmin() && <button onClick={() => reopen(f)} className={plainButton} style={plainButtonStyle}>Open again</button>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {data && data.total > PAGE && (
        <div className="flex items-center gap-3 mt-3 text-sm" style={muted}>
          <button disabled={!offset} onClick={() => setOffset(offset - PAGE)} className={plainButton} style={plainButtonStyle}>Previous</button>
          {offset + 1} to {Math.min(offset + PAGE, data.total)} of {data.total}
          <button disabled={offset + PAGE >= data.total} onClick={() => setOffset(offset + PAGE)} className={plainButton} style={plainButtonStyle}>Next</button>
        </div>
      )}
      {marking && (
        <ReasonDialog title="Mark as looked at?" button="Looked at" onClose={() => setMarking(null)}
          about={<><p>{marking.what}</p><p>Should be: {marking.expected}. Is: {marking.found}.</p></>}
          effect="This only notes that you checked it; no payment or balance changes. It opens again if the facts change."
          onRun={async (reason) => {
            await api.post("/payments/audit/marks", { ref: marking.ref, fingerprint: marking.fingerprint, reason });
            setMarking(null);
            changed();
          }} />
      )}
    </div>
  );
}

function PeriodSummary() {
  // Only drawn after the checks are loaded, so the date is always the browser's.
  const [start, setStart] = useState(() => { const n = new Date(); return local(new Date(n.getFullYear(), n.getMonth(), 1)); });
  const [end, setEnd] = useState(() => local(new Date()));
  const [data, setData] = useState<Summary | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    if (!start || !end) return;
    let old = false;
    api.get("/payments/audit/summary", { params: { start, end } })
      .then(({ data }) => { if (!old) { setData(data); setError(""); } })
      .catch((e) => { if (!old) { setData(null); setError(errorText(e)); } });
    return () => { old = true; };
  }, [start, end]);
  const num = `${td} text-right whitespace-nowrap`;
  return (
    <>
      <h2 className={head} style={strong}>What was posted, by kind</h2>
      <div className="flex flex-wrap gap-3 mb-3">
        <Field label="From"><input type="date" value={start} onChange={(e) => setStart(e.target.value)} className={inputClass} style={inputStyle} /></Field>
        <Field label="To"><input type="date" value={end} onChange={(e) => setEnd(e.target.value)} className={inputClass} style={inputStyle} /></Field>
      </div>
      {error && <Notice kind="bad">{error}</Notice>}
      {data?.count === 0 && <p className="text-sm mb-8" style={muted}>Nothing was posted in these days.</p>}
      {data && data.count > 0 && (
        <div className={`${box} mb-8`} style={boxStyle}>
          <table className="w-full text-sm">
            <thead><tr style={muted}><th className={th}>Kind</th>{["Entries", "Charges", "Credits", "Net"].map((h) => <th key={h} className={`${th} text-right`}>{h}</th>)}</tr></thead>
            {data.groups.map((g) => (
              <tbody key={g.group}>
                <tr className="border-t font-medium" style={{ ...line, ...strong }}>
                  <td className={td}>{g.group}</td><td className={num}>{g.count}</td><td /><td /><td className={num}>{money(g.net)}</td>
                </tr>
                {g.kinds.map((k) => (
                  <tr key={k.name} style={{ color: "var(--ct-text-secondary)" }}>
                    <td className={`${td} pl-8`}>{k.name}</td><td className={num}>{k.count}</td>
                    <td className={num}>{money(k.debit)}</td><td className={num}>{money(k.credit)}</td><td className={num}>{money(k.net)}</td>
                  </tr>
                ))}
              </tbody>
            ))}
            <tfoot>
              <tr className="border-t font-semibold" style={{ ...line, ...strong }}>
                <td className={td}>Total</td><td className={num}>{data.count}</td><td className={num}>{money(data.debit)}</td>
                <td className={num}>{money(data.credit)}</td><td className={num}>{money(data.net)}</td>
              </tr>
            </tfoot>
          </table>
          <p className="text-xs px-3 py-2" style={muted}>Bills and starting balances are not included.</p>
        </div>
      )}
      {!!data?.people.length && (
        <>
          <h2 className={head} style={strong}>Who did what</h2>
          <div className={box} style={boxStyle}>
            <table className="w-full text-sm">
              <thead><tr style={muted}><th className={th}>Person</th><th className={th}>Action</th><th className={`${th} text-right`}>Times</th></tr></thead>
              <tbody>
                {data.people.map((p) => (
                  <tr key={`${p.actor}|${p.action}`} className="border-t" style={line}>
                    <td className={td}>{p.actor}</td><td className={td}>{p.action}</td><td className={num}>{p.n}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </>
  );
}

export default function PaymentAuditPage() {
  const router = useRouter();
  const chosen = typeof router.query.check === "string" ? router.query.check : "";
  const [data, setData] = useState<{ checks: Check[]; wrong: number; to_check: number; posting_problem: string | null } | null>(null);
  const [error, setError] = useState("");
  const load = useCallback(() => {
    api.get("/payments/audit").then(({ data }) => { setData(data); setError(""); }).catch((e) => setError(errorText(e)));
  }, []);
  useEffect(() => { load(); }, [load]);
  const check = data?.checks.find((c) => c.key === chosen);

  return (
    <Layout title="Payments">
      <PaymentTabs />
      {error && <Notice kind="bad">{error}</Notice>}
      {data?.posting_problem && <Notice kind="bad">Daily posting: {data.posting_problem}.</Notice>}
      {!data && !error && <p className="text-sm" style={muted}>Checking...</p>}
      {data && (
        <>
          <p className="text-sm mb-3" style={{ color: "var(--ct-text-secondary)" }}>
            {data.wrong} where the numbers don&apos;t agree, {data.to_check} to look at. The audit only reads; it changes no payment.
          </p>
          <div className={`${box} mb-8`} style={boxStyle}>
            <table className="w-full text-sm">
              <thead><tr style={muted}><th className={th}>Check</th>{["Open", "Amount", "Looked at"].map((h) => <th key={h} className={`${th} text-right`}>{h}</th>)}</tr></thead>
              <tbody>
                {data.checks.map((c) => (
                  <tr key={c.key} className="border-t" style={{ ...line, background: c.key === chosen ? "var(--ct-surface-hover)" : undefined }}>
                    <td className={td}>
                      <button className="hover:underline text-left" aria-pressed={c.key === chosen}
                        onClick={() => router.replace({ pathname: "/payments/audit", query: { check: c.key } }, undefined, { shallow: true, scroll: false })}>{c.label}</button>
                      {c.off && <p className="text-xs" style={muted}>No limit is set. A manager sets one in the agent&apos;s rules.</p>}
                    </td>
                    <td className={`${td} text-right font-medium`}
                      style={{ color: !c.open ? "var(--ct-text-muted)" : c.kind === "WRONG" ? "var(--danger-light)" : "var(--ct-text-primary)" }}>{c.open}</td>
                    <td className={`${td} text-right`}>{c.open ? money(c.amount) : "—"}</td>
                    <td className={`${td} text-right`} style={muted}>{c.looked_at}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
      {check && <Findings key={check.key} check={check} onChanged={load} />}
      {data && <PeriodSummary />}
    </Layout>
  );
}

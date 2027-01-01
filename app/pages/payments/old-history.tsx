// Entries from the old system of a REP that was onboarded. For viewing only:
// nothing here changes what a customer owes or prints on a bill.
import { useCallback, useEffect, useState } from "react";
import ColumnMapper, { ImportResult } from "../../components/ColumnMapper";
import Layout from "../../components/Layout";
import {
  CustomerPicker, Dialog, Home, Notice, PaymentTabs, day, errorText, mainButton, mainButtonStyle, money, muted,
  plainButton, plainButtonStyle,
} from "../../components/PaymentParts";
import api from "../../utils/api";

interface Entry {
  id: number; old_customer_id: string | null; assigned_customer_id: string | null; assigned_by: string | null;
  customer_name: string | null; esi_id: string | null; entry_name: string | null; entry_date: string | null;
  posted_date: string | null; amount: number | null; raw_amount: string | null; raw_date: string | null;
  comments: string | null; made_by: string | null; entered_by: string | null; modified_by: string | null;
  modified_date: string | null; old_id: string | null; trans_type: string | null; charge_code: string | null;
  charge_desc: string | null; tax_code: string | null; tax_desc: string | null; quantity: string | null;
}
interface Found { total_rows: number; total_amount: number; unread_amounts: number; results: Entry[] }
interface Group {
  id: number; old_customer_id: string | null; customer_name: string | null; names: number; n: number; total: number;
  first_date: string | null; last_date: string | null;
}
interface LoadedFile { id: number; filename: string; rows_loaded: number; total_amount: number; loaded_by: string; created_at: string }
type Match = { id: number; old_customer_id: string | null; customer_name: string | null };

const PAGE = 200;
const box = "rounded-[var(--r-lg)] border overflow-x-auto";
const boxStyle = { background: "var(--ct-surface)", borderColor: "var(--ct-border-default)" };
const th = "px-3 py-2 text-left text-xs font-medium whitespace-nowrap";
const td = "px-3 py-2 align-top";
const line = { borderColor: "var(--ct-border-subtle)" };

function Heads({ names }: { names: string[] }) {
  return <thead><tr style={muted}>{names.map((n) => <th key={n} className={th}>{n}</th>)}</tr></thead>;
}

function MatchDialog({ about, onClose, onSaved }: { about: Match; onClose: () => void; onSaved: (rows: number) => void }) {
  const [home, setHome] = useState<Home | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const save = async () => {
    setBusy(true);
    setError("");
    try {
      const { data } = await api.post("/payments/old-history/assign", {
        customer_id: home?.customer_id, old_customer_id: about.old_customer_id,
        row_id: about.old_customer_id ? null : about.id,
      });
      onSaved(data.rows);
    } catch (e) {
      setError(errorText(e));
      setBusy(false);
    }
  };
  return (
    <Dialog title="Whose old history is this?">
      <p className="text-sm" style={{ color: "var(--ct-text-secondary)" }}>
        {about.old_customer_id
          ? `All entries of old customer ${about.old_customer_id}, ${about.customer_name || "no name"}, go to the customer you choose.`
          : `This one entry has no customer ID in the file (${about.customer_name || "no name"}).`}
      </p>
      <CustomerPicker label="Customer here" value={home} onPick={setHome} />
      {error && <p role="alert" className="text-sm" style={{ color: "var(--danger-light)" }}>{error}</p>}
      <div className="flex gap-2 justify-end">
        <button onClick={onClose} disabled={busy} className={plainButton} style={plainButtonStyle}>Cancel</button>
        <button onClick={save} disabled={busy || !home} className={mainButton} style={mainButtonStyle}>
          {busy ? "Saving..." : "Save"}
        </button>
      </div>
    </Dialog>
  );
}

interface Balances { rows: number; valid: number; written: boolean; errors: { row: number; reason: string }[] }

// The file is checked first; nothing is saved until the person presses Save, and only if every row is good.
function BalancesDialog({ onClose, onSaved }: { onClose: () => void; onSaved: (rows: number) => void }) {
  const [file, setFile] = useState<File | null>(null);
  const [check, setCheck] = useState<Balances | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const send = async (dry: boolean) => {
    const form = new FormData();
    form.append("file", file as File);
    form.append("dry_run", String(dry));
    setBusy(true);
    setError("");
    try {
      const { data } = await api.post<Balances>("/billing-engine/ledger/opening-balances", form);
      if (!dry && !data.errors.length) return onSaved(data.valid);
      setCheck(data);
    } catch (e) {
      setError(errorText(e));
    }
    setBusy(false);
  };
  return (
    <Dialog title="Load starting balances">
      <p className="text-sm" style={{ color: "var(--ct-text-secondary)" }}>
        What each customer of a new REP owed on the day they moved here. This does change what they owe and shows on their
        next bill. The file needs the columns ESI ID, Account Number (the customer ID), Amount (credit with a minus) and As Of Date.
      </p>
      <input type="file" accept=".csv,.xlsx,.xls" aria-label="Starting balances file" disabled={busy}
        onChange={(e) => { setFile(e.target.files?.[0] ?? null); setCheck(null); setError(""); }} />
      {check && (
        <div role="status" className="text-sm" style={{ color: check.errors.length ? "var(--danger-light)" : "var(--ct-text-primary)" }}>
          {check.errors.length ? `Nothing can be saved: ${check.errors.length} of ${check.rows} rows have a problem.` : `All ${check.rows} rows are good.`}
          {check.errors.slice(0, 10).map((e) => <p key={`${e.row}${e.reason}`}>Row {e.row}: {e.reason}</p>)}
        </div>
      )}
      {error && <p role="alert" className="text-sm" style={{ color: "var(--danger-light)" }}>{error}</p>}
      <div className="flex gap-2 justify-end">
        <button onClick={onClose} disabled={busy} className={plainButton} style={plainButtonStyle}>Cancel</button>
        {check && !check.errors.length && check.rows > 0
          ? <button onClick={() => send(false)} disabled={busy} className={mainButton} style={mainButtonStyle}>{busy ? "Saving..." : `Save ${check.rows} balances`}</button>
          : <button onClick={() => send(true)} disabled={busy || !file} className={mainButton} style={mainButtonStyle}>{busy ? "Checking..." : "Check the file"}</button>}
      </div>
    </Dialog>
  );
}

export default function OldHistoryPage() {
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState<ImportResult | null>(null);
  const [home, setHome] = useState<Home | null>(null);
  const [found, setFound] = useState<Found | null>(null);
  const [offset, setOffset] = useState(0);
  const [groups, setGroups] = useState<Group[] | null>(null);
  const [files, setFiles] = useState<LoadedFile[]>([]);
  const [match, setMatch] = useState<Match | null>(null);
  const [balances, setBalances] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [turn, setTurn] = useState(0);   // goes up when something was saved

  useEffect(() => {
    api.get("/payments/old-history/waiting")
      .then(({ data }) => { setGroups(data.results); setFiles(data.files); })
      .catch((e) => setError(errorText(e)));
  }, [turn]);

  const pick = useCallback((h: Home | null) => { setHome(h); setFound(null); setOffset(0); }, []);
  const customer = home?.customer_id;
  useEffect(() => {
    if (!customer) return;
    let old = false;
    api.get("/payments/old-history", { params: { customer_id: customer, limit: PAGE, offset } })
      .then(({ data }) => { if (!old) setFound(data); })
      .catch((e) => { if (!old) setError(errorText(e)); });
    return () => { old = true; };
  }, [customer, offset, turn]);

  if (loading) {
    return (
      <Layout title="Load old history">
        <div className="max-w-4xl">
          <p className="text-sm mb-5" style={muted}>
            Adjustments, late fees, returned payments and transfers from the old system of a new REP. They are kept for
            viewing only: they don&apos;t change what a customer owes and don&apos;t print on a bill.
          </p>
          <ColumnMapper fileType="HISTORY_SHEET" onCancel={() => setLoading(false)}
            onComplete={(r) => { setResult(r); setLoading(false); setTurn((t) => t + 1); }} />
        </div>
      </Layout>
    );
  }

  return (
    <Layout title="Payments">
      <PaymentTabs />
      <div className="flex items-start justify-between gap-4 mb-4">
        <p className="text-sm" style={muted}>
          Entries from the old system of a REP that joined. For viewing only: they don&apos;t change what a customer owes
          and don&apos;t print on a bill.
        </p>
        <button onClick={() => { setBalances(true); setMessage(""); }}
          className={`${plainButton} whitespace-nowrap ml-auto`} style={plainButtonStyle}>Load starting balances</button>
        <button onClick={() => { setLoading(true); setResult(null); setMessage(""); }}
          className={`${mainButton} whitespace-nowrap`} style={mainButtonStyle}>Load a file</button>
      </div>
      {error && <Notice kind="bad">{error}</Notice>}
      {message && <Notice kind="good">{message}</Notice>}
      {result && (
        <Notice kind={result.errors.length ? "bad" : "good"}>
          {result.processed ?? 0} {result.processed === 1 ? "row" : "rows"} loaded, total {money(result.total ?? 0)}.
          {!!result.skipped && ` ${result.skipped} were loaded before and skipped.`}
          {!!result.left_out && ` ${result.left_out} were totals or headings and left out.`}
          {result.errors.slice(0, 10).map((e) => <p key={e.row}>Row {e.row}: {e.error}</p>)}
          {result.errors.length > 10 && <p>and {result.errors.length - 10} more rows not loaded</p>}
        </Notice>
      )}

      <div className="max-w-md mb-4"><CustomerPicker label="Show one customer" value={home} onPick={pick} /></div>
      {home && found && (
        <div className="mb-8">
          <p className="text-sm mb-2" style={{ color: "var(--ct-text-secondary)" }}>
            {found.total_rows} old entries, total {money(found.total_amount)}
            {found.unread_amounts > 0 && `, without ${found.unread_amounts} whose amount could not be read`}
          </p>
          {found.results.length > 0 && (
            <div className={box} style={boxStyle}>
              <table className="w-full text-sm">
                <Heads names={["Date", "Entry", "Amount", "Made by", "Entered by", "Changed by", "Comments", "Old customer"]} />
                <tbody>
                  {found.results.map((r) => (
                    <tr key={r.id} className="border-t" style={line}>
                      <td className={`${td} whitespace-nowrap`}>
                        {r.entry_date ? day(r.entry_date) : `Can't be read: ${r.raw_date ?? "empty"}`}
                        {r.posted_date && r.posted_date !== r.entry_date && <p className="text-xs" style={muted}>posted {day(r.posted_date)}</p>}
                      </td>
                      <td className={td}>{r.entry_name || "No name given"}{r.old_id && <p className="text-xs" style={muted}>{r.old_id}</p>}
                        {[["Type", r.trans_type], ["Charge", [r.charge_code, r.charge_desc].filter(Boolean).join(" ")],
                          ["Tax", [r.tax_code, r.tax_desc].filter(Boolean).join(" ")], ["Quantity", r.quantity]]
                          .filter(([, v]) => v).map(([k, v]) => <p key={k} className="text-xs" style={muted}>{k}: {v}</p>)}
                      </td>
                      <td className={`${td} whitespace-nowrap`}>{r.amount != null ? money(r.amount) : `Can't be read: ${r.raw_amount ?? "empty"}`}</td>
                      <td className={td}>{r.made_by || "not given"}</td>
                      <td className={td}>{r.entered_by || "—"}</td>
                      <td className={td}>{r.modified_by || "—"}{r.modified_date && <p className="text-xs" style={muted}>{day(r.modified_date)}</p>}</td>
                      <td className={`${td} max-w-xs break-words`}>{r.comments || "—"}</td>
                      <td className={td}>
                        {r.old_customer_id || "not given"}
                        {r.assigned_customer_id && (
                          <p className="text-xs" style={muted}>
                            matched by {r.assigned_by}{" "}
                            <button onClick={() => setMatch(r)} className="hover:underline" style={{ color: "var(--accent-light)" }}>Change</button>
                          </p>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {found.total_rows > PAGE && (
            <div className="flex items-center gap-3 mt-3 text-sm" style={muted}>
              <button disabled={!offset} onClick={() => setOffset(offset - PAGE)} className={plainButton} style={plainButtonStyle}>Previous</button>
              {offset + 1} to {Math.min(offset + PAGE, found.total_rows)} of {found.total_rows}
              <button disabled={offset + PAGE >= found.total_rows} onClick={() => setOffset(offset + PAGE)} className={plainButton} style={plainButtonStyle}>Next</button>
            </div>
          )}
        </div>
      )}

      <h2 className="text-sm font-semibold mb-2" style={{ color: "var(--ct-text-primary)" }}>Customers we don&apos;t have</h2>
      {groups?.length === 0 && <p className="text-sm mb-8" style={muted}>None. Every old entry belongs to a customer here.</p>}
      {!!groups?.length && (
        <div className={`${box} mb-8`} style={boxStyle}>
          <table className="w-full text-sm">
            <Heads names={["Old customer ID", "Name", "Entries", "Total", "Dates", ""]} />
            <tbody>
              {groups.map((g) => (
                <tr key={g.id} className="border-t" style={line}>
                  <td className={td}>{g.old_customer_id || "not given"}</td>
                  <td className={td}>{g.customer_name || "—"}{g.names > 1 && <p className="text-xs" style={muted}>and {g.names - 1} other names</p>}</td>
                  <td className={td}>{g.n}</td>
                  <td className={td}>{money(g.total)}</td>
                  <td className={`${td} whitespace-nowrap`}>{day(g.first_date)}{g.last_date !== g.first_date && ` to ${day(g.last_date)}`}</td>
                  <td className={`${td} text-right`}>
                    <button onClick={() => setMatch(g)} className={plainButton} style={plainButtonStyle}>Choose customer</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {files.length > 0 && (
        <>
          <h2 className="text-sm font-semibold mb-2" style={{ color: "var(--ct-text-primary)" }}>Files loaded</h2>
          <div className={box} style={boxStyle}>
            <table className="w-full text-sm">
              <Heads names={["File", "Rows", "Total", "Loaded by", "Date"]} />
              <tbody>
                {files.map((f) => (
                  <tr key={f.id} className="border-t" style={line}>
                    <td className={td}>{f.filename}</td><td className={td}>{f.rows_loaded}</td>
                    <td className={td}>{money(f.total_amount)}</td><td className={td}>{f.loaded_by}</td>
                    <td className={td}>{day(f.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}

      {balances && <BalancesDialog onClose={() => setBalances(false)} onSaved={(n) => {
        setBalances(false);
        setMessage(`${n} starting ${n === 1 ? "balance" : "balances"} saved.`);
      }} />}
      {match && (
        <MatchDialog about={match} onClose={() => setMatch(null)} onSaved={(rows) => {
          setMatch(null);
          setMessage(`${rows} old ${rows === 1 ? "entry" : "entries"} matched.`);
          setTurn((t) => t + 1);
        }} />
      )}
    </Layout>
  );
}

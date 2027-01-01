import React, { useCallback, useEffect, useState } from "react";
import Layout from "../../components/Layout";
import { cardStyle } from "../../components/PriceForecastingLayout";
import { ErrorText, headStyle, muted, primaryButton, primaryStyle, rowStyle } from "../../components/SettlementLayout";
import api from "../../utils/api";
import { apiErrorMessage } from "../../utils/apiError";

type Kind = "BLOCKS" | "HOURLY" | "CONFIRMATION";
type Status = "PENDING" | "APPROVED" | "DECLINED" | "UNDONE";
type Value = string | number | null;
interface Field { field: string; name: string }
interface LoadRow {
  id: number; kind: Kind; source_name: string; status: Status; deals?: number; made_by: string; made_at: string;
  decided_by: string | null; decided_at: string | null; undone_by: string | null; undone_at: string | null;
}
type Deal = Record<string, Value> & {
  deal_key: number; line_no: number; left_out: boolean; lines: number; hours: number; mwh: number; dollars: number;
  first_day: string | null; last_day: string | null; volume_mw: number | null; price: number | null;
};
interface Problem { message: string; field: string | null; reason: string | null; lines: number; rows: number[]; deals: number[] }
interface LoadDetail extends Omit<LoadRow, "deals"> {
  note: string | null; deals: Deal[]; fields: Field[]; problems: Problem[]; warnings: string[];
  in_book: { rows: number; changed: number; deleted: number } | null;
}
type Line = Record<string, Value> & { id: number; line_no: number };
interface Ask {
  message: string; sheet: string; sheets: string[]; only_sheet: boolean; header_row: number; fields: Field[];
  headings: { column: number; heading: string; example: string }[]; columns: Record<string, number>;
}
type Target = { deal_key?: number; line_id?: number; reason?: string | null };

const KIND: Record<Kind, string> = { BLOCKS: "Block table", HOURLY: "Hourly sheet", CONFIRMATION: "Confirmation" };
const STATUS: Record<Status, string> = { PENDING: "Waiting for approval", APPROVED: "Approved", DECLINED: "Declined", UNDONE: "Undone" };
const CHOICES: Record<string, string[]> = {
  block_type: ["7x24", "7x16", "5x16", "2x16", "7x8"],
  location: ["HB_HOUSTON", "HB_NORTH", "HB_SOUTH", "HB_WEST", "LZ_HOUSTON", "LZ_NORTH", "LZ_SOUTH", "LZ_WEST"],
  buy_sell: ["Buy", "Sell"],
  instrument_type: ["FIXED", "HEAT_RATE", "GAS_BASIS", "INDEX"],
  source: ["ICE", "BILATERAL", "NYMEX"],
};
const DATES = ["trade_date", "delivery_start", "delivery_end", "oper_date"];
const inputClass = "border rounded-[var(--r-sm)] px-2 py-1 text-sm";
const inputStyle = { background: "var(--ct-surface)", borderColor: "var(--ct-border-default)", color: "var(--ct-text-primary)" };
const plainButton = "px-3 py-1.5 text-sm rounded-[var(--r-sm)] border disabled:opacity-50";
const linkButton = "text-xs hover:underline disabled:opacity-50";
const accent = { color: "var(--accent-light)" };

const number = (n: number | null, most = 2, least = 0) =>
  n == null ? "—" : n.toLocaleString("en-US", { minimumFractionDigits: least, maximumFractionDigits: most });
const dollars = (n: number | null) => (n == null ? "—" : `${n < 0 ? "-" : ""}$${number(Math.abs(n), 2, 2)}`);
const day = (d: string | null) =>
  d ? new Date(`${d.slice(0, 10)}T00:00:00`).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" }) : "—";
const when = (t: string | null) => (t ? new Date(t).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" }) : "");

/** One value for a line, a deal, or every line with the same trouble. */
function SetValue({ fields, busy, label, onSet }: {
  fields: Field[]; busy: boolean; label: string; onSet: (field: string, value: string) => Promise<boolean>;
}) {
  const [field, setField] = useState(fields[0].field);
  const [value, setValue] = useState("");
  const name = fields.find((f) => f.field === field)?.name ?? "Value";
  const props = {
    value, "aria-label": name, className: inputClass, style: inputStyle,
    onChange: (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) => setValue(e.target.value),
  };
  return (
    <form className="flex flex-wrap items-center gap-2"
      onSubmit={async (e) => { e.preventDefault(); if (await onSet(field, value)) setValue(""); }}>
      {fields.length > 1 && (
        <select aria-label="What to change" className={inputClass} style={inputStyle} value={field}
          onChange={(e) => { setField(e.target.value); setValue(""); }}>
          {fields.map((f) => <option key={f.field} value={f.field}>{f.name}</option>)}
        </select>
      )}
      {CHOICES[field] ? (
        <select {...props}>
          <option value="">Choose…</option>
          {CHOICES[field].map((c) => <option key={c} value={c}>{c.replace("_", " ")}</option>)}
        </select>
      ) : <input {...props} type={DATES.includes(field) ? "date" : "text"} placeholder={name} />}
      <button type="submit" className={linkButton} style={accent} disabled={busy || !value.trim()}>{label}</button>
    </form>
  );
}

/** Asked only when the headings of a sheet are not clear. */
function ChooseColumns({ ask, busy, onRead }: { ask: Ask; busy: boolean; onRead: (layout: object) => void }) {
  const [columns, setColumns] = useState<Record<string, number>>(ask.columns);
  const [row, setRow] = useState(String(ask.header_row));
  const [sheet, setSheet] = useState(ask.sheet);
  const fieldAt = (column: number) => Object.keys(columns).find((f) => columns[f] === column) ?? "";
  const choose = (column: number, field: string) =>
    setColumns((old) => {
      const next = Object.fromEntries(Object.entries(old).filter(([f, c]) => c !== column && f !== field));
      return field ? { ...next, [field]: column } : next;
    });
  const sameSheet = sheet === ask.sheet && !ask.only_sheet;
  const sameRow = row === String(ask.header_row);
  return (
    <div className="rounded-[var(--r-lg)] border p-4 space-y-3" style={cardStyle}>
      <p className="text-sm font-medium" style={{ color: "var(--ct-text-primary)" }}>{ask.message}</p>
      <div className="flex flex-wrap items-center gap-4 text-sm" style={{ color: "var(--ct-text-secondary)" }}>
        {ask.sheets.length > 1 && (
          <label>Sheet{" "}
            <select className={inputClass} style={inputStyle} value={sheet} onChange={(e) => setSheet(e.target.value)}>
              {ask.sheets.map((s) => <option key={s}>{s}</option>)}
            </select>
          </label>
        )}
        {sameSheet && (
          <label>Headings are in row{" "}
            <input type="number" min={1} className={`${inputClass} w-20`} style={inputStyle} value={row} onChange={(e) => setRow(e.target.value)} />
          </label>
        )}
      </div>
      {sameSheet && sameRow && (
        <div className="overflow-auto max-h-96">
          <table className="text-sm">
            <thead><tr>{["Heading in the sheet", "First value", "What it is"].map((h) => (
              <th key={h} className="px-3 py-2 text-xs font-medium text-left" style={headStyle}>{h}</th>))}</tr></thead>
            <tbody>
              {ask.headings.map((h) => (
                <tr key={h.column} className="border-t" style={rowStyle}>
                  <td className="px-3 py-1.5">{h.heading}</td>
                  <td className="px-3 py-1.5" style={muted}>{h.example}</td>
                  <td className="px-3 py-1.5">
                    <select aria-label={`What ${h.heading} is`} className={inputClass} style={inputStyle} value={fieldAt(h.column)}
                      onChange={(e) => choose(h.column, e.target.value)}>
                      <option value="">Not used</option>
                      {ask.fields.map((f) => <option key={f.field} value={f.field}>{f.name}</option>)}
                    </select>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <button type="button" className={primaryButton} style={primaryStyle} disabled={busy}
        onClick={() => onRead(!sameSheet ? { sheet } : !sameRow ? { sheet, header_row: Number(row) } : { sheet, header_row: ask.header_row, columns })}>
        {busy ? "Reading…" : !sameSheet ? "Read this sheet" : !sameRow ? "Use this row" : "Read with these columns"}
      </button>
    </div>
  );
}

function Hours({ load, deal, fields, busy, onSet }: {
  load: LoadDetail; deal: Deal; fields: Field[]; busy: boolean; onSet: (field: string, value: string, target: Target) => Promise<boolean>;
}) {
  const [lines, setLines] = useState<Line[] | null>(null);
  const [error, setError] = useState("");
  const [open, setOpen] = useState<number | null>(null);
  useEffect(() => { // read again after every change to the load
    let current = true;
    api.get<Line[]>(`/portfolio/deals/loads/${load.id}/lines`, { params: { deal_key: deal.deal_key } })
      .then((r) => current && setLines(r.data))
      .catch((e) => current && setError(apiErrorMessage(e, "The hours could not be read.")));
    return () => { current = false; };
  }, [load, deal.deal_key]);
  if (!lines) return error ? <ErrorText>{error}</ErrorText> : <p className="text-xs" style={muted}>Reading the hours…</p>;
  return (
    <div className="overflow-auto max-h-80">
      <table className="text-xs tabular-nums">
        <thead><tr>{["Row", "Date", "Hour ending", "Location", "MW", "Price", "Sleeve fee", ""].map((h, i) => (
          <th key={i} className="px-3 py-1.5 font-medium text-left sticky top-0" style={headStyle}>{h}</th>))}</tr></thead>
        <tbody>
          {lines.map((l) => (
            <tr key={l.id} className="border-t" style={rowStyle}>
              <td className="px-3 py-1">{l.line_no}</td>
              <td className="px-3 py-1 whitespace-nowrap">{day(l.oper_date as string)}</td>
              <td className="px-3 py-1">{l.hour_ending ?? "—"}</td>
              <td className="px-3 py-1">{l.location ?? "—"}</td>
              <td className="px-3 py-1 text-right">{number(l.volume_mw as number, 4)}</td>
              <td className="px-3 py-1 text-right">{number(l.price as number, 4, 2)}</td>
              <td className="px-3 py-1 text-right">{l.sleeve_fee == null ? "—" : number(l.sleeve_fee as number, 4, 2)}</td>
              <td className="px-3 py-1">
                {load.status === "PENDING" && (open === l.id
                  ? <SetValue fields={fields} busy={busy} label="Save" onSet={(f, v) => onSet(f, v, { line_id: l.id })} />
                  : <button type="button" className={linkButton} style={accent} onClick={() => setOpen(l.id)}>Change</button>)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function LoadCard({ load, onChange }: { load: LoadDetail; onChange: (d: LoadDetail) => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [open, setOpen] = useState<number | null>(null);
  const base = `/portfolio/deals/loads/${load.id}`;
  const pending = load.status === "PENDING";
  const hourly = load.kind === "HOURLY";
  const book = hourly ? "DAM" : "Hedging";
  const used = load.deals.filter((d) => !d.left_out);
  const total = (f: "hours" | "mwh" | "dollars") => used.reduce((s, d) => s + d[f], 0);
  const summary = `${used.length} deal${used.length === 1 ? "" : "s"}, ${number(total("mwh"))} MWh, ${dollars(total("dollars"))}`;

  const run = async (call: () => Promise<{ data: LoadDetail }>) => {
    setBusy(true);
    setError("");
    try {
      onChange((await call()).data);
      return true;
    } catch (e) {
      setError(apiErrorMessage(e, "That did not work."));
      return false;
    } finally {
      setBusy(false);
    }
  };
  const set = (field: string, value: string, target: Target) => run(() => api.put(`${base}/value`, { field, value, ...target }));
  const approve = () => {
    if (window.confirm(`Put these into ${book}? ${summary}.`)) run(() => api.post(`${base}/approve`));
  };
  const decline = () => {
    if (window.confirm(`Decline this load? Nothing goes into ${book}.`)) run(() => api.post(`${base}/decline`));
  };
  const undo = async () => {
    // Read again first: rows may have been changed in Hedging or DAM since this page was opened.
    let now = load.in_book;
    try { now = (await api.get<LoadDetail>(base)).data.in_book ?? now; } catch { /* the undo itself will say what is wrong */ }
    const since = now?.changed ? ` ${now.changed} of them were changed by hand since; those changes go too.` : "";
    if (window.confirm(`Take ${now?.rows ?? "all"} ${hourly ? "hours" : "deals"} of this load out of ${book}?${since} The history keeps a copy.`))
      run(() => api.post(`${base}/undo`));
  };

  const heads = ["Deal", "Buy/Sell", hourly ? "Location" : "Block and location", "Delivery", hourly ? "Average MW" : "MW", "Hours", "MWh", "Price", "Sleeve fee ($/MWh)", "Dollars", ""];
  return (
    <div className="rounded-[var(--r-lg)] border p-4 space-y-4" style={cardStyle}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold" style={{ color: "var(--ct-text-primary)" }}>Load {load.id} · {load.source_name}</h2>
          <p className="text-xs mt-0.5" style={muted}>{KIND[load.kind]}, goes into {book} · {STATUS[load.status]} · {summary}</p>
          {load.note && <p className="text-xs mt-1" style={{ color: "var(--ct-text-secondary)" }}>{load.note}</p>}
          {load.in_book && (load.in_book.changed > 0 || load.in_book.deleted > 0) && (
            <p className="text-xs mt-1" style={{ color: "var(--amber-light)" }}>
              Since approval, by hand in {book}: {load.in_book.changed} changed, {load.in_book.deleted} deleted.
            </p>
          )}
        </div>
        <div className="flex gap-2">
          {pending && <button type="button" className={plainButton} style={inputStyle} disabled={busy} onClick={decline}>Decline</button>}
          {pending && (
            <button type="button" className={primaryButton} style={primaryStyle} disabled={busy || load.problems.length > 0} onClick={approve}>
              Approve
            </button>
          )}
          {load.status === "APPROVED" && (
            <button type="button" className={plainButton} style={{ ...inputStyle, color: "var(--danger-light)" }} disabled={busy} onClick={undo}>Undo this load</button>
          )}
        </div>
      </div>
      <ErrorText>{error}</ErrorText>

      {load.problems.length > 0 && (
        <div className="space-y-2">
          <p className="text-sm font-medium" style={{ color: "var(--danger-light)" }}>To settle before approval</p>
          <ul className="space-y-2">
            {load.problems.slice(0, 50).map((p) => (
              <li key={`${p.field}|${p.reason}|${p.message}`} className="text-sm flex flex-wrap items-center gap-x-4 gap-y-1" style={{ color: "var(--ct-text-primary)" }}>
                <span>
                  {p.message}
                  {p.rows.length > 0 && <span className="text-xs" style={muted}> · {load.kind === "CONFIRMATION" ? "deal" : "row"} {p.rows.join(", ")}{p.lines > p.rows.length && p.rows.length === 10 ? " and more" : ""}</span>}
                </span>
                {p.field && (
                  <SetValue fields={load.fields.filter((f) => f.field === p.field)} busy={busy}
                    label={p.lines > 1 ? `Set for all ${number(p.lines)}` : "Set"} onSet={(f, v) => set(f, v, { reason: p.reason })} />
                )}
              </li>
            ))}
          </ul>
          {load.problems.length > 50 && <p className="text-xs" style={muted}>and {load.problems.length - 50} more</p>}
        </div>
      )}
      {load.warnings.length > 0 && (
        <div className="space-y-1">
          <p className="text-sm font-medium" style={{ color: "var(--amber-light)" }}>Please check</p>
          {load.warnings.slice(0, 20).map((w) => <p key={w} className="text-sm" style={{ color: "var(--ct-text-primary)" }}>{w}</p>)}
          {load.warnings.length > 20 && <p className="text-xs" style={muted}>and {load.warnings.length - 20} more</p>}
        </div>
      )}

      <div className="overflow-auto">
        <table className="w-full text-sm tabular-nums">
          <thead><tr>{heads.map((h, i) => (
            <th key={i} className={`px-3 py-2 text-xs font-medium whitespace-nowrap ${i >= 4 && i <= 9 ? "text-right" : "text-left"}`} style={headStyle}>{h}</th>))}</tr></thead>
          <tbody>
            {load.deals.map((d) => (
              <React.Fragment key={d.deal_key}>
                <tr className="border-t" style={{ ...rowStyle, opacity: d.left_out ? 0.5 : 1 }}>
                  <td className="px-3 py-2 font-medium">{d.deal_number ?? "—"}{d.left_out && <span className="text-xs font-normal"> (left out)</span>}</td>
                  <td className="px-3 py-2">{d.buy_sell ?? "—"}</td>
                  <td className="px-3 py-2 whitespace-nowrap">{hourly ? d.location ?? "—" : `${d.block_type ?? "—"} · ${d.location ?? "—"}`}</td>
                  <td className="px-3 py-2 whitespace-nowrap">{day(d.first_day)}{d.last_day !== d.first_day && ` to ${day(d.last_day)}`}</td>
                  <td className="px-3 py-2 text-right">{number(d.volume_mw, 4)}</td>
                  <td className="px-3 py-2 text-right">{number(d.hours)}</td>
                  <td className="px-3 py-2 text-right">{number(d.mwh)}</td>
                  <td className="px-3 py-2 text-right">{number(d.price, 4, 2)}</td>
                  <td className="px-3 py-2 text-right">
                    {pending ? (
                      <input key={String(d.sleeve_fee ?? "")} defaultValue={String(d.sleeve_fee ?? "")} inputMode="decimal" disabled={busy}
                        aria-label={`Sleeve fee for ${d.deal_number ?? "this deal"}`} className={`${inputClass} w-24 text-right`} style={inputStyle}
                        onKeyDown={(e) => { if (e.key === "Enter") e.currentTarget.blur(); }}
                        onBlur={async (e) => {
                          const box = e.currentTarget;
                          if (box.value.trim() !== box.defaultValue && !(await set("sleeve_fee", box.value.trim(), { deal_key: d.deal_key }))) box.value = box.defaultValue;
                        }} />
                    ) : number(d.sleeve_fee as number | null, 4, 2)}
                  </td>
                  <td className="px-3 py-2 text-right">{dollars(d.dollars)}</td>
                  <td className="px-3 py-2 text-right whitespace-nowrap space-x-3">
                    <button type="button" className={linkButton} style={accent} onClick={() => setOpen(open === d.deal_key ? null : d.deal_key)}>
                      {open === d.deal_key ? "Close" : pending ? "Details and change" : "Details"}
                    </button>
                    {pending && (
                      <button type="button" className={linkButton} style={accent} disabled={busy}
                        onClick={() => run(() => api.put(`${base}/left-out`, { deal_key: d.deal_key, left_out: !d.left_out }))}>
                        {d.left_out ? "Put back" : "Leave out"}
                      </button>
                    )}
                  </td>
                </tr>
                {open === d.deal_key && (
                  <tr style={rowStyle}>
                    <td colSpan={heads.length} className="px-3 pb-4 space-y-3">
                      {!hourly && (
                        <p className="text-xs" style={{ color: "var(--ct-text-secondary)" }}>
                          {load.fields.map((f) => `${f.name}: ${d[f.field] ?? (f.field === "instrument_type" ? "FIXED (not given)" : f.field === "source" ? "BILATERAL (not given)" : "—")}`).join(" · ")}
                        </p>
                      )}
                      {pending && (
                        <div className="flex flex-wrap items-center gap-2 text-xs" style={muted}>
                          <span>Change {hourly ? "all hours of this deal" : "this deal"}:</span>
                          <SetValue fields={load.fields} busy={busy} label="Save" onSet={(f, v) => set(f, v, { deal_key: d.deal_key })} />
                        </div>
                      )}
                      {hourly && <Hours load={load} deal={d} fields={load.fields} busy={busy} onSet={set} />}
                    </td>
                  </tr>
                )}
              </React.Fragment>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export default function DealEntryPage() {
  const [loads, setLoads] = useState<LoadRow[] | null>(null);
  const [load, setLoad] = useState<LoadDetail | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [pasted, setPasted] = useState("");
  const [ask, setAsk] = useState<Ask | null>(null);
  const [round, setRound] = useState(0); // a new picker after each load, so the same file can be chosen again
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const reload = useCallback(() =>
    api.get<LoadRow[]>("/portfolio/deals/loads").then((r) => setLoads(r.data))
      .catch((e) => setError(apiErrorMessage(e, "The earlier loads could not be read."))), []);
  useEffect(() => { reload(); }, [reload]);

  const show = async (id: number) => {
    setError("");
    try {
      setLoad((await api.get<LoadDetail>(`/portfolio/deals/loads/${id}`)).data);
    } catch (e) {
      setError(apiErrorMessage(e, "This load could not be read."));
    }
  };

  const read = async (layout?: object) => {
    setBusy(true);
    setError("");
    const form = new FormData();
    if (file) form.append("file", file);
    else form.append("pasted", pasted);
    if (layout) form.append("layout", JSON.stringify(layout));
    try {
      const { data } = await api.post<{ id?: number; needs_columns?: Ask }>("/portfolio/deals/loads", form, { headers: { "Content-Type": "multipart/form-data" } });
      setAsk(data.needs_columns ?? null);
      if (data.id) {
        setFile(null);
        setPasted("");
        setRound((n) => n + 1);
        await Promise.all([show(data.id), reload()]);
      } else {
        setLoad(null);
      }
    } catch (e) {
      setError(apiErrorMessage(e, "The deals could not be read."));
    }
    setBusy(false);
  };

  const lastStep = (l: LoadRow) =>
    l.undone_at ? `${l.undone_by}, ${when(l.undone_at)}` : l.decided_at ? `${l.decided_by}, ${when(l.decided_at)}` : "";

  return (
    <Layout title="Deal Entry">
      <div className="space-y-6">
        <div>
          <h1 className="text-xl font-bold" style={{ color: "var(--ct-text-primary)" }}>Deal Entry</h1>
          <p className="text-xs mt-0.5" style={muted}>Forward deals go into Hedging and hourly deals into DAM, only after you approve them.</p>
        </div>

        <div className="rounded-[var(--r-lg)] border p-4 space-y-3" style={cardStyle}>
          <label className="block text-sm" style={{ color: "var(--ct-text-secondary)" }}>
            <span className="block mb-1">Block table or hourly sheet (.xlsx, .csv), or a trade confirmation (.pdf)</span>
            <input key={round} type="file" accept=".xlsx,.xlsm,.csv,.pdf" disabled={busy}
              onChange={(e) => { setFile(e.target.files?.[0] ?? null); setAsk(null); setError(""); }} />
          </label>
          {!file && (
            <label className="block text-sm" style={{ color: "var(--ct-text-secondary)" }}>
              <span className="block mb-1">Or paste deals, one on each line (such as NLZ 20MW 7x24 Cal&apos;21 33.18), rows copied from a spreadsheet (deal number, deal, HB or LZ, price, MWh, Buy or Sell, sleeve fee), or the text of a confirmation</span>
              <textarea rows={3} className={`${inputClass} w-full`} style={inputStyle} value={pasted} disabled={busy} onChange={(e) => setPasted(e.target.value)} />
            </label>
          )}
          <div className="flex flex-wrap items-center gap-3">
            <button type="button" className={primaryButton} style={primaryStyle} disabled={busy || (!file && !pasted.trim())} onClick={() => read()}>
              {busy ? "Reading…" : "Read deals"}
            </button>
            <p className="text-xs" style={muted}>Confirmations are read by the AI chosen in settings. Sheets and one-line deals are not sent to any AI.</p>
          </div>
        </div>
        <ErrorText>{error}</ErrorText>
        {ask && <ChooseColumns key={`${ask.sheet}|${ask.header_row}|${ask.message}`} ask={ask} busy={busy} onRead={read} />}

        {load && <LoadCard key={load.id} load={load} onChange={(d) => { setLoad(d); reload(); }} />}

        {loads?.length === 0 && <p className="text-sm" style={muted}>No deals have been given yet.</p>}
        {loads && loads.length > 0 && (
          <div className="rounded-[var(--r-lg)] border overflow-auto" style={cardStyle}>
            <table className="w-full text-sm">
              <thead><tr>{["Load", "What", "From", "Deals", "Status", "Given by", "Decided by"].map((h) => (
                <th key={h} className="px-3 py-2 text-xs font-medium text-left whitespace-nowrap" style={headStyle}>{h}</th>))}</tr></thead>
              <tbody>
                {loads.map((l) => (
                  <tr key={l.id} className="border-t" style={rowStyle}>
                    <td className="px-3 py-2">
                      <button type="button" className="hover:underline font-medium" style={accent} onClick={() => show(l.id)}>Open {l.id}</button>
                    </td>
                    <td className="px-3 py-2 whitespace-nowrap">{KIND[l.kind]}</td>
                    <td className="px-3 py-2">{l.source_name}</td>
                    <td className="px-3 py-2">{l.deals}</td>
                    <td className="px-3 py-2 whitespace-nowrap">{STATUS[l.status]}</td>
                    <td className="px-3 py-2 text-xs">{l.made_by}, {when(l.made_at)}</td>
                    <td className="px-3 py-2 text-xs">{lastStep(l)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </Layout>
  );
}

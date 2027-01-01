import { useCallback, useEffect, useState } from "react";
import Layout from "../../components/Layout";
import {
  CustomerPicker, Dialog, Field, HistoryDialog, Home, Notice, PaymentTabs, ReasonDialog, day, errorText, inputClass,
  inputStyle, mainButton, mainButtonStyle, money, muted, plainButton, plainButtonStyle, wide, words,
} from "../../components/PaymentParts";
import { isReasonValid } from "../../components/RevertUnpostDialogs";
import api from "../../utils/api";
import { isAdmin } from "../../utils/auth";

type Direction = "charge" | "credit";
interface Row {
  id: number; entry_no: string; account_number: string | null; esi_id: string; customer_name: string | null;
  amount: number; tax_amount: number; reference: string | null; description: string | null;
  entry_date: string; posted_date: string | null; status: string; entered_by: string; reason: string | null;
  source: "manual" | "transfer" | "waiver" | "cancel_rebill" | "correction"; type_id: number | null;
  invoice_number: string | null; corrected_by: string | null; can_unpost: boolean; can_correct: boolean;
}
interface AdjType { id: number; name: string; direction: Direction | "either"; usual_amount: number | null; active: number | boolean; summary_group: string; fee_for: string | null }
interface RebillItem {
  id: number; edi_type: string; kind: string; esi_id: string; service_start: string | null; service_end: string | null;
  invoice_number: string | null; kwh_before: number | null; kwh_after: number | null;
  customer_id: string | null; amount: number | null; why: string;
}
interface Fee { id: number; bill: string | null; date: string; amount: number; left: number }

const PAGE = 100;
const today = () => new Date().toLocaleDateString("en-CA");   // YYYY-MM-DD, local day
const link = "text-xs hover:underline";

function Reason({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  return (
    <Field label="Reason (at least 10 characters, not printed on the bill)">
      <textarea value={value} onChange={(e) => onChange(e.target.value)} rows={2} maxLength={500} className={wide} style={inputStyle} />
    </Field>
  );
}

// Runs a save, keeps the error, and locks the buttons meanwhile.
function useSave(onDone: () => void) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const save = async (work: () => Promise<unknown>) => {
    setBusy(true);
    setError("");
    try {
      await work();
      onDone();
    } catch (e) {
      setError(errorText(e));
      setBusy(false);
    }
  };
  return { busy, error, save };
}

function Buttons({ busy, error, ok, label, onClose, onSave }: {
  busy: boolean; error: string; ok: boolean; label: string; onClose: () => void; onSave: () => void;
}) {
  return (
    <>
      {error && <p role="alert" className="text-sm" style={{ color: "var(--danger-light)" }}>{error}</p>}
      <div className="flex gap-2 justify-end">
        <button onClick={onClose} disabled={busy} className={plainButton} style={plainButtonStyle}>Cancel</button>
        <button onClick={onSave} disabled={busy || !ok} className={mainButton} style={mainButtonStyle}>
          {busy ? "Saving..." : label}
        </button>
      </div>
    </>
  );
}

// Add, edit, or settle a cancel/rebill item that needs a person.
function AdjustmentDialog({ types, row, item, onClose, onSaved }: {
  types: AdjType[]; row?: Row; item?: RebillItem; onClose: () => void; onSaved: () => void;
}) {
  const [home, setHome] = useState<Home | null>(null);
  const [typeId, setTypeId] = useState(row?.type_id ? String(row.type_id) : "");
  const [direction, setDirection] = useState<Direction>(
    (row?.amount ?? item?.amount ?? 1) < 0 || row?.source === "waiver" ? "credit" : "charge");
  const [amount, setAmount] = useState(row ? String(Math.abs(row.amount)) : item?.amount ? String(Math.abs(item.amount)) : "");
  const [tax, setTax] = useState(row?.tax_amount ? String(Math.abs(row.tax_amount)) : "");
  const [date, setDate] = useState(row ? row.entry_date.slice(0, 10) : today());
  const [reason, setReason] = useState("");
  const { busy, error, save } = useSave(onSaved);
  const waiver = row?.source === "waiver";
  const typed = !item && (!row || row.source === "manual");
  const type = types.find((t) => String(t.id) === typeId);
  const fixed = waiver || (!!type && type.direction !== "either");

  const pickType = (id: string) => {
    setTypeId(id);
    const t = types.find((x) => String(x.id) === id);
    if (!t) return;
    if (t.direction !== "either") setDirection(t.direction);
    if (t.usual_amount != null) setAmount(String(t.usual_amount));
  };
  const body = {
    direction, amount, tax_amount: tax || null, type_id: typed ? Number(typeId) : null, entry_date: date || null,
    reason: reason.trim(),
  };
  const go = () => save(() => row
    ? api.patch(`/payments/adjustments/${row.id}`, body)
    : api.post("/payments/adjustments", { ...body, customer_id: home?.customer_id, cancel_rebill_id: item?.id }));

  return (
    <Dialog title={row ? "Edit adjustment" : item ? "Adjustment for a cancel/rebill" : "Add adjustment"}>
      {row ? (
        <p className="text-sm" style={{ color: "var(--ct-text-secondary)" }}>
          {row.customer_name || "No name"}, customer {row.account_number}. For another customer, void this one and enter it again.
        </p>
      ) : (
        <CustomerPicker label="Customer" start={item ? item.customer_id ?? item.esi_id : ""} value={home} onPick={setHome} />
      )}
      {item && <p className="text-xs" style={muted}>{item.why}</p>}
      <div className="grid grid-cols-2 gap-3">
        {typed && (
          <Field label="Type">
            <select value={typeId} onChange={(e) => pickType(e.target.value)} className={wide} style={inputStyle}>
              <option value="" disabled>Choose a type</option>
              {types.filter((t) => t.active || t.id === row?.type_id).map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
            </select>
          </Field>
        )}
        <Field label="Charge or credit">
          <select value={direction} disabled={fixed} onChange={(e) => setDirection(e.target.value as Direction)}
            className={wide} style={inputStyle}>
            <option value="charge">Charge (customer owes more)</option>
            <option value="credit">Credit (customer owes less)</option>
          </select>
        </Field>
        <Field label="Amount">
          <input type="number" min="0" step="0.01" value={amount} onChange={(e) => setAmount(e.target.value)} className={wide} style={inputStyle} />
        </Field>
        {!waiver && (
          <Field label="Tax (optional)">
            <input type="number" min="0" step="0.01" value={tax} onChange={(e) => setTax(e.target.value)} className={wide} style={inputStyle} />
          </Field>
        )}
        <Field label="Date">
          <input type="date" value={date} onChange={(e) => setDate(e.target.value)} className={wide} style={inputStyle} />
        </Field>
      </div>
      <Reason value={reason} onChange={setReason} />
      <Buttons busy={busy} error={error} label={row ? "Save" : "Save as pending"} onClose={onClose} onSave={go}
        ok={Number(amount) > 0 && isReasonValid(reason) && (!!row || !!home) && (!typed || !!typeId)} />
    </Dialog>
  );
}

function TransferDialog({ onClose, onSaved }: { onClose: () => void; onSaved: () => void }) {
  const [from, setFrom] = useState<Home | null>(null);
  const [to, setTo] = useState<Home | null>(null);
  const [amount, setAmount] = useState("");
  const [date, setDate] = useState(today());
  const [reason, setReason] = useState("");
  const { busy, error, save } = useSave(onSaved);
  return (
    <Dialog title="Transfer between two customers">
      <CustomerPicker label="From (will owe less)" value={from} onPick={setFrom} />
      <CustomerPicker label="To (will owe more)" value={to} onPick={setTo} />
      <div className="grid grid-cols-2 gap-3">
        <Field label="Amount">
          <input type="number" min="0" step="0.01" value={amount} onChange={(e) => setAmount(e.target.value)} className={wide} style={inputStyle} />
        </Field>
        <Field label="Date">
          <input type="date" value={date} onChange={(e) => setDate(e.target.value)} className={wide} style={inputStyle} />
        </Field>
      </div>
      <Reason value={reason} onChange={setReason} />
      <Buttons busy={busy} error={error} label="Save as pending" onClose={onClose}
        ok={!!from && !!to && Number(amount) > 0 && isReasonValid(reason)}
        onSave={() => save(() => api.post("/payments/adjustments/transfer", {
          from_customer_id: from?.customer_id, to_customer_id: to?.customer_id, amount, entry_date: date || null, reason: reason.trim(),
        }))} />
    </Dialog>
  );
}

function WaiveDialog({ onClose, onSaved }: { onClose: () => void; onSaved: () => void }) {
  const [home, setHome] = useState<Home | null>(null);
  const [found, setFound] = useState<{ customer: string; fees: Fee[]; error: string } | null>(null);
  const [feeId, setFeeId] = useState<number | null>(null);
  const [amount, setAmount] = useState("");
  const [reason, setReason] = useState("");
  const { busy, error, save } = useSave(onSaved);
  const customer = home?.customer_id;

  useEffect(() => {
    if (!customer) return;
    let old = false;
    api.get("/payments/adjustments/late-fees", { params: { customer_id: customer } })
      .then(({ data }) => { if (!old) setFound({ customer, fees: data.results, error: "" }); })
      .catch((e) => { if (!old) setFound({ customer, fees: [], error: errorText(e) }); });
    return () => { old = true; };
  }, [customer]);

  // Fees of the customer on screen only, never of the one chosen before.
  const now = found && found.customer === customer ? found : null;
  const fee = now?.fees.find((f) => f.id === feeId);
  return (
    <Dialog title="Waive a late fee">
      <CustomerPicker label="Customer" value={home} onPick={setHome} />
      {now?.error && <p role="alert" className="text-sm" style={{ color: "var(--danger-light)" }}>{now.error}</p>}
      {now && !now.error && !now.fees.length && <p className="text-sm" style={muted}>This customer has no late fees.</p>}
      {now?.fees.map((f) => (
        <label key={f.id} className="flex items-center gap-2 text-sm"
          style={{ color: f.left > 0 ? "var(--ct-text-secondary)" : "var(--ct-text-muted)" }}>
          <input type="radio" name="fee" disabled={f.left <= 0} checked={feeId === f.id}
            onChange={() => { setFeeId(f.id); setAmount(String(f.left)); }} />
          {money(f.amount)} on {day(f.date)}{f.bill ? `, bill ${f.bill}` : ""}
          {f.left <= 0 ? " (already waived)" : f.left < f.amount ? ` (${money(f.left)} left)` : ""}
        </label>
      ))}
      {fee && (
        <Field label={`Amount to waive (up to ${money(fee.left)})`}>
          <input type="number" min="0" max={fee.left} step="0.01" value={amount} onChange={(e) => setAmount(e.target.value)} className={wide} style={inputStyle} />
        </Field>
      )}
      <p className="text-xs" style={muted}>The late fee stays; the waiver is a separate credit.</p>
      <Reason value={reason} onChange={setReason} />
      <Buttons busy={busy} error={error} label="Save as pending" onClose={onClose}
        ok={!!fee && Number(amount) > 0 && Number(amount) <= fee.left && isReasonValid(reason)}
        onSave={() => save(() => api.post("/payments/adjustments/waive-late-fee", { fee_entry_id: fee?.id, amount, reason: reason.trim() }))} />
    </Dialog>
  );
}

function TypesDialog({ types, onClose, onSaved }: { types: AdjType[]; onClose: () => void; onSaved: () => Promise<void> }) {
  const blank = { id: 0, name: "", direction: "either", usual_amount: "", active: true, summary_group: "Miscellaneous", returned_fee: false };
  const [v, setV] = useState(blank);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const save = async () => {
    setBusy(true);
    setError("");
    const body = { name: v.name, direction: v.direction, usual_amount: v.usual_amount || null, active: v.active,
                   summary_group: v.summary_group, returned_fee: v.returned_fee };
    try {
      if (v.id) await api.put(`/payments/adjustments/types/${v.id}`, body);
      else await api.post("/payments/adjustments/types", body);
      await onSaved();
      setV(blank);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog title="Adjustment types" wide>
      <table className="w-full text-sm" style={{ color: "var(--ct-text-secondary)" }}>
        <thead>
          <tr className="text-xs text-left" style={muted}>
            <th className="py-1 font-medium">Name</th><th className="font-medium">Charge or credit</th>
            <th className="font-medium">Group in the summary</th>
            <th className="font-medium text-right">Usual amount</th><th></th>
          </tr>
        </thead>
        <tbody>
          {types.map((t) => (
            <tr key={t.id} className="border-t" style={{ borderColor: "var(--ct-border-subtle)", opacity: t.active ? 1 : 0.55 }}>
              <td className="py-1.5">{t.name}{!t.active && " (not used)"}
                {t.fee_for && <p className="text-xs" style={muted}>suggested after a returned payment</p>}</td>
              <td>{t.direction}</td>
              <td>{t.summary_group}</td>
              <td className="text-right">{money(t.usual_amount)}</td>
              <td className="text-right">
                <button className={link} aria-label={`Edit type ${t.name}`} onClick={() => {
                  setError("");
                  setV({ id: t.id, name: t.name, direction: t.direction, active: !!t.active,
                         summary_group: t.summary_group, returned_fee: !!t.fee_for,
                         usual_amount: t.usual_amount == null ? "" : String(t.usual_amount) });
                }}>Edit</button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="border-t pt-3" style={{ borderColor: "var(--ct-border-default)" }}>
        <p className="text-sm font-medium mb-2" style={{ color: "var(--ct-text-primary)" }}>{v.id ? "Edit type" : "New type"}</p>
        <div className="grid grid-cols-2 gap-3 items-end">
          <Field label="Name">
            <input value={v.name} maxLength={100} onChange={(e) => setV({ ...v, name: e.target.value })} className={wide} style={inputStyle} />
          </Field>
          <Field label="Charge or credit">
            <select value={v.direction} onChange={(e) => setV({ ...v, direction: e.target.value, returned_fee: v.returned_fee && e.target.value === "charge" })} className={wide} style={inputStyle}>
              <option value="either">Either</option><option value="charge">Charge</option><option value="credit">Credit</option>
            </select>
          </Field>
          <Field label="Usual amount (optional)">
            <input type="number" min="0" step="0.01" value={v.usual_amount} onChange={(e) => setV({ ...v, usual_amount: e.target.value })} className={wide} style={inputStyle} />
          </Field>
          <Field label="Group in the summary">
            <select value={v.summary_group} onChange={(e) => setV({ ...v, summary_group: e.target.value })} className={wide} style={inputStyle}>
              {["Credit card", "Disconnect/Reconnect", "Miscellaneous"].map((g) => <option key={g}>{g}</option>)}
            </select>
          </Field>
        </div>
        <label className="flex items-center gap-2 text-sm mt-2" style={{ color: "var(--ct-text-secondary)" }}>
          <input type="checkbox" checked={v.active} onChange={(e) => setV({ ...v, active: e.target.checked, returned_fee: v.returned_fee && e.target.checked })} />
          In use
        </label>
        <label className="flex items-center gap-2 text-sm mt-2" style={{ color: "var(--ct-text-secondary)" }}>
          <input type="checkbox" checked={v.returned_fee} disabled={v.direction !== "charge" || !v.active}
            onChange={(e) => setV({ ...v, returned_fee: e.target.checked })} />
          Returned payment fee: the agent suggests it for payments returned from now on (a charge; one type only)
        </label>
      </div>
      {error && <p role="alert" className="text-sm" style={{ color: "var(--danger-light)" }}>{error}</p>}
      <div className="flex gap-2 justify-end">
        <button onClick={onClose} disabled={busy} className={plainButton} style={plainButtonStyle}>Close</button>
        {v.id > 0 && <button onClick={() => setV(blank)} disabled={busy} className={plainButton} style={plainButtonStyle}>New type instead</button>}
        <button onClick={save} disabled={busy || !v.name.trim()} className={mainButton} style={mainButtonStyle}>
          {busy ? "Saving..." : v.id ? "Save type" : "Add type"}
        </button>
      </div>
    </Dialog>
  );
}

type Open =
  | { kind: "add" | "transfer" | "waive" | "types" }
  | { kind: "item" | "noItem"; item: RebillItem }
  | { kind: "edit" | "void" | "unpost" | "correct" | "history"; row: Row };

export default function AdjustmentsPage() {
  const [admin, setAdmin] = useState(false);
  const [view, setView] = useState<"pending" | "posted">("pending");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(0);
  const [data, setData] = useState<{ results: Row[]; total: number; counts: { pending: number; posted: number } } | null>(null);
  const [types, setTypes] = useState<AdjType[]>([]);
  const [items, setItems] = useState<RebillItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [itemsError, setItemsError] = useState("");
  const [posting, setPosting] = useState<number | null>(null);
  const [open, setOpen] = useState<Open | null>(null);
  const rows = data?.results ?? [];
  const total = data?.total ?? 0;

  useEffect(() => { setAdmin(isAdmin()); }, []);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const { data: d } = await api.get("/payments/adjustments", {
        params: { status: view, search: search || undefined, offset: page * PAGE, limit: PAGE },
      });
      if (!d.results.length && page > 0) return setPage(0);
      setData(d);
      setError("");
    } catch (e) {
      setError(errorText(e));
    } finally {
      setLoading(false);
    }
  }, [view, search, page]);

  useEffect(() => {
    const t = setTimeout(load, 250);
    return () => clearTimeout(t);
  }, [load]);

  const loadTypes = useCallback(async () => {
    try {
      setTypes((await api.get("/payments/adjustments/types")).data.results);
    } catch (e) {
      setError(errorText(e));
    }
  }, []);

  // Cancel/rebill differences become pending adjustments; what is left needs a person.
  const loadItems = useCallback(async (): Promise<number> => {
    try {
      const { data: d } = await api.post("/payments/adjustments/from-cancel-rebill");
      setItems(d.need_amount);
      setItemsError("");
      return d.made;
    } catch (e) {
      setItemsError(`Cancel/rebill items could not be read: ${errorText(e)}`);
      return 0;
    }
  }, []);

  useEffect(() => {
    const t = setTimeout(async () => {
      loadTypes();
      if (await loadItems()) load();
    }, 0);
    return () => clearTimeout(t);
    // Once, when the page opens.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const close = () => setOpen(null);
  const done = () => { close(); load(); loadItems(); };
  const post = async (r: Row) => {
    setPosting(r.id);
    try {
      await api.post(`/payments/adjustments/${r.id}/post`);
      await load();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setPosting(null);
    }
  };
  const run = (r: Row, what: string) => async (reason: string) => {
    await api.post(`/payments/adjustments/${r.id}/${what}`, { reason });
    done();
  };
  const signed = (r: Row) => r.amount + r.tax_amount;
  const about = (r: Row) => (
    <>
      <p className="font-medium" style={{ color: "var(--ct-text-primary)" }}>{r.customer_name || r.account_number || r.esi_id}</p>
      <p>{r.reference || words(r.source)}, {money(Math.abs(signed(r)))} {signed(r) < 0 ? "credit" : "charge"}, {day(r.entry_date)}</p>
      {r.source === "transfer" && <p>Both sides of the transfer change together.</p>}
    </>
  );
  const box = { background: "var(--ct-surface)", borderColor: "var(--ct-border-default)" };

  return (
    <Layout title="Payments">
      <PaymentTabs />
      {error && <Notice kind="bad">{error}</Notice>}
      {itemsError && <Notice kind="bad">{itemsError}</Notice>}

      {items.length > 0 && (
        <div className="rounded-[var(--r-lg)] border px-5 py-3 mb-4 text-sm" style={box}>
          <p className="font-medium mb-1" style={{ color: "var(--ct-text-primary)" }}>
            Cancel/rebill items that need a person ({items.length})
          </p>
          <div className="max-h-56 overflow-y-auto">
            {items.map((x) => (
              <div key={x.id} className="flex flex-wrap gap-x-4 gap-y-1 items-center py-1.5 border-t"
                style={{ borderColor: "var(--ct-border-subtle)", color: "var(--ct-text-secondary)" }}>
                <span className="font-mono text-xs">{x.customer_id ?? x.esi_id}</span>
                <span>{x.kind}, service {day(x.service_start)} to {day(x.service_end)}</span>
                {x.amount != null && <span>{money(x.amount)}</span>}
                {x.edi_type === "867" && x.kwh_before != null && x.kwh_after != null &&
                  <span>{x.kwh_before.toLocaleString()} → {x.kwh_after.toLocaleString()} kWh</span>}
                <span className="text-xs" style={muted}>{x.why}</span>
                <button onClick={() => setOpen({ kind: "item", item: x })} className={`${link} ml-auto`} style={{ color: "var(--accent-light)" }}>
                  Enter adjustment
                </button>
                {admin && <button onClick={() => setOpen({ kind: "noItem", item: x })} className={link}>No adjustment needed</button>}
              </div>
            ))}
          </div>
        </div>
      )}

      <div className="rounded-[var(--r-lg)] border px-5 py-3 mb-4 flex flex-wrap items-center gap-3 text-sm" style={box}>
        {(["pending", "posted"] as const).map((k) => (
          <button key={k} aria-pressed={view === k} onClick={() => { setView(k); setPage(0); setData((d) => d && { ...d, results: [], total: 0 }); }}
            className="px-3 py-1.5 text-sm rounded-[var(--r-sm)] font-medium"
            style={view === k ? { background: "var(--accent-light-tint)", color: "var(--accent-light)" } : muted}>
            {k === "pending" ? "Pending" : "Posted"}{data ? ` (${data.counts[k]})` : ""}
          </button>
        ))}
        <input value={search} onChange={(e) => { setSearch(e.target.value); setPage(0); }}
          placeholder="Customer, ESI ID, type or entry" aria-label="Search adjustments" className={`${inputClass} w-60`} style={inputStyle} />
        <div className="ml-auto flex flex-wrap gap-2">
          {admin && <button onClick={() => setOpen({ kind: "types" })} className={plainButton} style={plainButtonStyle}>Types</button>}
          <button onClick={() => setOpen({ kind: "waive" })} className={plainButton} style={plainButtonStyle}>Waive late fee</button>
          <button onClick={() => setOpen({ kind: "transfer" })} className={plainButton} style={plainButtonStyle}>Transfer</button>
          <button onClick={() => setOpen({ kind: "add" })} className={mainButton} style={mainButtonStyle}>Add adjustment</button>
        </div>
      </div>

      <div className="rounded-[var(--r-lg)] border overflow-x-auto" style={box}>
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b text-xs uppercase tracking-wide text-left"
              style={{ background: "var(--ct-surface-hover)", borderColor: "var(--ct-border-default)", color: "var(--ct-text-muted)" }}>
              {["Entry", "Customer ID", "Customer", "Type", "Amount", view === "posted" ? "Posted" : "Date", "Reason", "Entered by", ""].map((h, i) => (
                <th key={i} className={`px-4 py-3 font-medium ${h === "Amount" ? "text-right" : ""}`}>{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {!rows.length && (
              <tr><td colSpan={9} className="py-16 text-center" style={muted}>
                {loading ? "Loading..." : `No ${view} adjustments${search ? " match" : ""}`}
              </td></tr>
            )}
            {rows.map((r) => (
              <tr key={r.id} className="border-b last:border-0 align-top"
                style={{ borderColor: "var(--ct-border-subtle)", color: "var(--ct-text-secondary)" }}>
                <td className="px-4 py-3 text-xs whitespace-nowrap">{r.entry_no}</td>
                <td className="px-4 py-3 font-mono text-xs" style={{ color: "var(--ct-text-primary)" }}>{r.account_number || "—"}</td>
                <td className="px-4 py-3" style={{ color: "var(--ct-text-primary)" }}>
                  {r.customer_name || "—"}
                  <p className="font-mono text-xs" style={muted}>{r.esi_id}</p>
                </td>
                <td className="px-4 py-3">
                  {r.reference || words(r.source)}
                  {r.description && <p className="text-xs" style={muted}>{r.description}</p>}
                </td>
                <td className="px-4 py-3 text-right whitespace-nowrap">
                  <span className="font-semibold" style={{ color: "var(--ct-text-primary)" }}>{money(Math.abs(signed(r)))}</span>
                  <p className="text-xs">{signed(r) < 0 ? "credit" : "charge"}{r.tax_amount ? `, ${money(Math.abs(r.tax_amount))} tax` : ""}</p>
                </td>
                <td className="px-4 py-3 whitespace-nowrap">
                  {day(view === "posted" ? r.posted_date : r.entry_date)}
                  {r.invoice_number && <p className="text-xs" style={muted}>on bill {r.invoice_number}</p>}
                  {r.corrected_by && <p className="text-xs" style={muted}>corrected by {r.corrected_by}</p>}
                </td>
                <td className="px-4 py-3 text-xs max-w-[240px]">{r.reason || "—"}</td>
                <td className="px-4 py-3 text-xs">{r.entered_by}</td>
                <td className="px-4 py-3 whitespace-nowrap space-x-3" style={muted}>
                  {r.status === "pending" && admin && (
                    <button onClick={() => post(r)} disabled={posting !== null} className={`${link} font-medium`} style={{ color: "var(--accent-light)" }}>
                      {posting === r.id ? "Posting..." : "Post"}
                    </button>
                  )}
                  {r.status === "pending" && r.source !== "transfer" &&
                    <button onClick={() => setOpen({ kind: "edit", row: r })} className={link}>Edit</button>}
                  {r.status === "pending" && <button onClick={() => setOpen({ kind: "void", row: r })} className={link}>Void</button>}
                  {admin && r.can_unpost && <button onClick={() => setOpen({ kind: "unpost", row: r })} className={link}>Unpost</button>}
                  {admin && r.can_correct && <button onClick={() => setOpen({ kind: "correct", row: r })} className={link}>Correct</button>}
                  <button onClick={() => setOpen({ kind: "history", row: r })} className={link}>History</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {total > PAGE && (
          <div className="border-t px-4 py-3 flex items-center gap-3 text-sm" style={{ borderColor: "var(--ct-border-default)", color: "var(--ct-text-muted)" }}>
            {page * PAGE + 1}–{Math.min((page + 1) * PAGE, total)} of {total.toLocaleString()}
            <button disabled={!page} onClick={() => setPage(page - 1)} className={plainButton} style={plainButtonStyle}>Previous</button>
            <button disabled={(page + 1) * PAGE >= total} onClick={() => setPage(page + 1)} className={plainButton} style={plainButtonStyle}>Next</button>
          </div>
        )}
      </div>

      {open?.kind === "add" && <AdjustmentDialog types={types} onClose={close} onSaved={done} />}
      {open?.kind === "item" && <AdjustmentDialog types={types} item={open.item} onClose={close} onSaved={done} />}
      {open?.kind === "edit" && <AdjustmentDialog types={types} row={open.row} onClose={close} onSaved={done} />}
      {open?.kind === "transfer" && <TransferDialog onClose={close} onSaved={done} />}
      {open?.kind === "waive" && <WaiveDialog onClose={close} onSaved={done} />}
      {open?.kind === "types" && <TypesDialog types={types} onClose={close} onSaved={loadTypes} />}
      {open?.kind === "history" &&
        <HistoryDialog title="Adjustment history" query={`ledger_entry_id=${open.row.id}`} onClose={close} />}
      {open?.kind === "void" && (
        <ReasonDialog title="Void this adjustment?" about={about(open.row)} button="Void" onClose={close} onRun={run(open.row, "void")}
          effect="It will never be posted. To put it on another customer, enter it again there." />
      )}
      {open?.kind === "noItem" && (
        <ReasonDialog title="No adjustment needed?" button="Close this item" onClose={close}
          about={<p>{open.item.kind}, {open.item.customer_id ?? open.item.esi_id}, service {day(open.item.service_start)} to {day(open.item.service_end)}</p>}
          effect="The item leaves this list and nothing changes for the customer. This can't be undone here."
          onRun={async (reason) => {
            await api.post(`/payments/adjustments/from-cancel-rebill/${open.item.id}/close`, { reason });
            close();
            await loadItems();
          }} />
      )}
      {open?.kind === "unpost" && (
        <ReasonDialog title="Unpost this adjustment?" about={about(open.row)} button="Unpost" onClose={close} onRun={run(open.row, "unpost")}
          effect="It goes back to pending, and the collections balance goes back with it." />
      )}
      {open?.kind === "correct" && (
        <ReasonDialog title="Correct this adjustment?" about={about(open.row)} button="Correct" onClose={close} onRun={run(open.row, "correct")}
          effect="It is on a posted bill, so it stays. An entry for the opposite amount goes on the next bill." />
      )}
    </Layout>
  );
}

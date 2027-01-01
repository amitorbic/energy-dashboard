// Returned payments: a person gives the bank's list, the agent finds the payment, a person confirms.
import { useCallback, useEffect, useState } from "react";
import Layout from "../../../components/Layout";
import {
  AgentTabs, Dialog, Field, Notice, PaymentTabs, ReasonDialog, day, errorText, inputStyle, mainButton, mainButtonStyle, money, muted,
  plainButton, plainButtonStyle, wide,
} from "../../../components/PaymentParts";
import { isReasonValid } from "../../../components/RevertUnpostDialogs";
import api from "../../../utils/api";

interface Payment {
  id: number; customer_id: string | null; customer_name: string | null; amount: number; payment_date: string | null;
  reference_number: string | null; method: string | null; same_reference: boolean; same_customer: boolean;
}
interface Suggestion {
  id: number; kind: "RETURNED" | "FEE"; payment_id: number | null; customer_id: string | null; amount: number | null; item_date: string | null;
  reference: string | null; reason: string | null; status: string; decided_by: string | null; decided_note: string | null; payments: Payment[];
}
interface Data { total: number; results: Suggestion[]; fee_type: { name: string; usual_amount: number | null } | null }

const box = "rounded-[var(--r-lg)] border px-4 py-3 mb-3 text-sm";
const boxStyle = { background: "var(--ct-surface)", borderColor: "var(--ct-border-default)", color: "var(--ct-text-secondary)" };
const strong = { color: "var(--ct-text-primary)" };

function FeeDialog({ x, type, onClose, onSaved }: { x: Suggestion; type: string; onClose: () => void; onSaved: () => void }) {
  const [amount, setAmount] = useState(x.amount == null ? "" : String(x.amount));
  const [reason, setReason] = useState(`Payment ${x.payment_id} was returned by the bank`);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const save = async () => {
    setBusy(true);
    try {
      await api.post(`/payments/agent/suggestions/${x.id}/fee`, { amount: Number(amount), reason: reason.trim() });
      onSaved();
    } catch (e) {
      setError(errorText(e));
      setBusy(false);
    }
  };
  return (
    <Dialog title={`Charge ${type}?`}>
      <p className="text-sm" style={{ color: "var(--ct-text-secondary)" }}>
        Customer {x.customer_id}. It becomes a pending adjustment; an admin posts it.
      </p>
      <Field label="Amount"><input type="number" min="0" step="0.01" value={amount} onChange={(e) => setAmount(e.target.value)} className={wide} style={inputStyle} /></Field>
      <Field label="Reason (at least 10 characters, not printed on the bill)">
        <textarea value={reason} onChange={(e) => setReason(e.target.value)} rows={2} maxLength={500} className={wide} style={inputStyle} />
      </Field>
      {error && <p role="alert" className="text-sm" style={{ color: "var(--danger-light)" }}>{error}</p>}
      <div className="flex gap-2 justify-end">
        <button onClick={onClose} disabled={busy} className={plainButton} style={plainButtonStyle}>Cancel</button>
        <button onClick={save} disabled={busy || !(Number(amount) > 0) || !isReasonValid(reason)} className={mainButton} style={mainButtonStyle}>
          {busy ? "Saving..." : "Save as pending"}
        </button>
      </div>
    </Dialog>
  );
}

type Open = { kind: "confirm"; x: Suggestion; p: Payment } | { kind: "fee" | "decline"; x: Suggestion };

export default function ReturnedPage() {
  const [show, setShow] = useState<"pending" | "decided">("pending");
  const [data, setData] = useState<Data | null>(null);
  const [lines, setLines] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [open, setOpen] = useState<Open | null>(null);

  const load = useCallback(() => api.get<Data>("/payments/agent/suggestions", { params: { show } })
    .then(({ data }) => setData(data)).catch((e) => setError(errorText(e))), [show]);
  useEffect(() => { load(); }, [load]);

  const run = async (work: () => Promise<string>) => {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      setMessage(await work());
      setOpen(null);
    } catch (e) {
      setOpen(null);
      setError(errorText(e));
    }
    await load();
    setBusy(false);
  };
  const close = () => setOpen(null);

  return (
    <Layout title="Payments">
      <PaymentTabs />
      <AgentTabs />
      {error && <Notice kind="bad">{error}</Notice>}
      {message && <Notice kind="good">{message}</Notice>}

      <div className={box} style={boxStyle}>
        <Field label="Returned payments from the bank, one per line: date, amount, check or reference number, customer ID, reason">
          <textarea value={lines} onChange={(e) => setLines(e.target.value)} rows={4} className={wide} style={inputStyle}
            placeholder={"12/20/2026, 120.50, 10442, , Insufficient funds"} />
        </Field>
        <div className="flex flex-wrap items-center gap-3 mt-2">
          <button disabled={busy || !lines.trim()} className={mainButton} style={mainButtonStyle}
            onClick={() => run(async () => {
              const { data } = await api.post("/payments/agent/returned", { lines });
              setLines("");
              return `${data.added} added.${data.known ? ` ${data.known} were entered before and left out.` : ""}`;
            })}>Find the payments</button>
          <span className="text-xs" style={muted}>
            You can paste from a sheet. Leave the check number or the customer ID empty if the bank doesn&apos;t give it. Don&apos;t enter bank account numbers.
          </span>
        </div>
      </div>
      {data && !data.fee_type && (
        <p className="text-sm mb-3" style={muted}>
          No fee is suggested for returned payments: an admin first chooses the fee under Adjustments, Types.
        </p>
      )}

      <div className="flex gap-2 my-4">
        {(["pending", "decided"] as const).map((k) => (
          <button key={k} aria-pressed={show === k} onClick={() => { setShow(k); setData(null); }} className="px-3 py-1.5 text-sm rounded-[var(--r-sm)] font-medium"
            style={show === k ? { background: "var(--accent-light-tint)", color: "var(--accent-light)" } : muted}>{k === "pending" ? "To decide" : "Decided"}</button>
        ))}
      </div>
      {!data && !error && <p className="text-sm" style={muted}>Loading...</p>}
      {data?.results.length === 0 && <p className="text-sm" style={muted}>{show === "pending" ? "Nothing to decide." : "Nothing decided yet."}</p>}
      {data?.results.map((x) => (
        <div key={x.id} className={box} style={boxStyle}>
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
            <span className="font-medium" style={strong}>
              {x.kind === "FEE" ? `Fee for returned payment ${x.payment_id}` : "Returned payment"} {x.amount != null && money(x.amount)}
            </span>
            <span>{day(x.item_date)}</span>
            {x.reference && <span>Reference {x.reference}</span>}
            {x.customer_id && <span>Customer {x.customer_id}</span>}
            <span>{x.reason}</span>
            {x.status === "PENDING" ? (
              <span className="ml-auto flex gap-2">
                {x.kind === "FEE" && data.fee_type && (
                  <button disabled={busy} onClick={() => setOpen({ kind: "fee", x })} className={mainButton} style={mainButtonStyle}>Charge the fee</button>
                )}
                <button disabled={busy} onClick={() => setOpen({ kind: "decline", x })} className={plainButton} style={plainButtonStyle}>
                  {x.kind === "FEE" ? "No fee" : "Not ours"}
                </button>
              </span>
            ) : (
              <span className="ml-auto text-xs" style={muted}>
                {x.status === "CONFIRMED" ? "Confirmed" : "Declined"} by {x.decided_by}{x.kind === "RETURNED" && x.payment_id && `, payment ${x.payment_id}`}
                {x.decided_note && `: ${x.decided_note}`}
              </span>
            )}
          </div>
          {x.kind === "RETURNED" && x.status === "PENDING" && (x.payments.length === 0
            ? <p className="text-xs mt-2" style={muted}>No posted payment with this amount and this reference or customer ID.</p>
            : x.payments.map((p) => (
              <div key={p.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 border-t mt-2 pt-2" style={{ borderColor: "var(--ct-border-subtle)" }}>
                <span>Payment {p.id}</span><span>{p.payment_date ? day(p.payment_date) : "no date"}</span><span>{money(p.amount)}</span>
                <span>Customer {p.customer_id || "not given"}{p.customer_name && `, ${p.customer_name}`}</span>
                <span className="text-xs" style={muted}>
                  Same amount{p.same_reference && `, same reference ${p.reference_number}`}{p.same_customer && ", same customer"}
                </span>
                <button disabled={busy} onClick={() => setOpen({ kind: "confirm", x, p })} className={`${plainButton} ml-auto`} style={plainButtonStyle}>This one was returned</button>
              </div>
            )))}
        </div>
      ))}
      {data && data.total > data.results.length && <p className="text-sm" style={muted}>Showing {data.results.length} of {data.total}.</p>}

      {open?.kind === "confirm" && (
        <Dialog title="Mark this payment as returned?">
          <p className="text-sm" style={{ color: "var(--ct-text-secondary)" }}>
            Payment {open.p.id}, {money(open.p.amount)}, customer {open.p.customer_id || "not given"}. The customer owes this amount again. Bank&apos;s reason: {open.x.reason}.
          </p>
          <div className="flex gap-2 justify-end">
            <button onClick={close} disabled={busy} className={plainButton} style={plainButtonStyle}>Cancel</button>
            <button disabled={busy} className={mainButton} style={mainButtonStyle} onClick={() => run(async () => {
              await api.post(`/payments/agent/suggestions/${open.x.id}/returned`, { payment_id: open.p.id });
              return `Payment ${open.p.id} is marked returned.`;
            })}>{busy ? "Saving..." : "Mark returned"}</button>
          </div>
        </Dialog>
      )}
      {open?.kind === "fee" && data?.fee_type && (
        <FeeDialog x={open.x} type={data.fee_type.name} onClose={close}
          onSaved={() => { close(); setMessage("The fee is a pending adjustment now."); load(); }} />
      )}
      {open?.kind === "decline" && (
        <ReasonDialog title={open.x.kind === "FEE" ? "No fee for this payment?" : "Is this return not ours?"} button="Save" onClose={close}
          about={<p>{open.x.reason} {open.x.amount != null && money(open.x.amount)}</p>} effect="Nothing changes for the customer. It isn't suggested again."
          onRun={async (reason) => {
            await api.post(`/payments/agent/suggestions/${open.x.id}/decline`, { reason });
            close();
            await load();
          }} />
      )}
    </Layout>
  );
}

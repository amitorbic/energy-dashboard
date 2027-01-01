import { useState } from "react";
import api from "../utils/api";
import { isAdmin } from "../utils/auth";
import {
  Dialog, day, errorText, inputClass, inputStyle, mainButton, mainButtonStyle, money, plainButton, plainButtonStyle,
} from "./PaymentParts";

export interface CreditMove { from_customer_id: string; to_customer_id: string; amount: number }
interface Meter { customer_id: string; esi_id: string; name: string | null; status: string; owed: number; share: number }
export interface Split {
  meters: Meter[]; credits: CreditMove[]; total_owed: number; reason: string | null;
  needs_admin: boolean; one_meter: boolean; bill_date: string | null;
}

export function CreditMoves({ credits }: { credits: CreditMove[] }) {
  return (
    <ul className="text-xs space-y-1" style={{ color: "var(--ct-text-secondary)" }}>
      {credits.map((c) => (
        <li key={`${c.from_customer_id} ${c.to_customer_id}`}>
          {money(c.amount)} credit from <span className="font-mono">{c.from_customer_id}</span> to{" "}
          <span className="font-mono">{c.to_customer_id}</span>
        </li>
      ))}
    </ul>
  );
}

const cents = (s: string) => Math.round(Number(s) * 100);
const valid = (s: string) => /^\d*\.?\d{0,2}$/.test(s.trim());

export default function SplitDialog({ id, customerId, amount, split, onClose, onPosted }: {
  id: number; customerId: string; amount: number; split: Split; onClose: () => void; onPosted: () => void;
}) {
  const [shares, setShares] = useState(split.meters.map((m) => m.share.toFixed(2)));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const allValid = shares.every(valid);
  const left = Math.round(amount * 100) - shares.reduce((s, x) => s + (cents(x) || 0), 0);
  const tooMany = split.one_meter && shares.filter((x) => cents(x) > 0).length > 1;
  const adminOnly = split.needs_admin && !isAdmin();

  // What moves between the meters first, so "after" is what each will owe.
  const moved = (c: string) => split.credits.reduce(
    (s, x) => s + (x.from_customer_id === c ? x.amount : 0) - (x.to_customer_id === c ? x.amount : 0), 0);

  const post = async () => {
    setBusy(true);
    try {
      const { data } = await api.post("/payments/waiting/post", {
        items: [{
          id, customer_id: customerId,
          shares: split.meters.map((m, i) => ({
            customer_id: m.customer_id, owed: m.owed, amount: (cents(shares[i]) || 0) / 100,
          })),
        }],
      });
      if (data.posted.length) return onPosted();
      setError(data.skipped[0]?.reason ?? "Not posted");
    } catch (e) {
      setError(errorText(e));
    }
    setBusy(false);
  };

  return (
    <Dialog title={`Split ${money(amount)} across the master account's meters`} wide>
      <p className="text-sm" style={{ color: "var(--ct-text-secondary)" }}>
        Master account <span className="font-mono text-xs">{customerId}</span>
        {split.bill_date && <>, last bill {day(split.bill_date)}</>}. The meters owe {money(split.total_owed)} in total.
      </p>
      {split.reason && <p className="text-sm" style={{ color: "var(--amber-light)" }}>{split.reason}.</p>}
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b text-xs uppercase tracking-wide text-left"
            style={{ borderColor: "var(--ct-border-default)", color: "var(--ct-text-muted)" }}>
            <th className="py-2 pr-3 font-medium">Meter</th>
            <th className="py-2 px-3 font-medium text-right">Owes</th>
            <th className="py-2 px-3 font-medium text-right">Share</th>
            <th className="py-2 pl-3 font-medium text-right">Owes after</th>
          </tr>
        </thead>
        <tbody>
          {split.meters.map((m, i) => (
            <tr key={m.customer_id} className="border-b last:border-0"
              style={{ borderColor: "var(--ct-border-subtle)", color: "var(--ct-text-secondary)" }}>
              <td className="py-2 pr-3">
                <p style={{ color: "var(--ct-text-primary)" }}>{m.name || "No name"}</p>
                <p className="text-xs"><span className="font-mono">{m.customer_id}</span>
                  {i === 0 ? ", master" : ""}{m.status !== "active" ? `, ${m.status.replace(/_/g, " ")}` : ""}</p>
              </td>
              <td className="py-2 px-3 text-right">{money(m.owed)}</td>
              <td className="py-2 px-3 text-right">
                <input value={shares[i]} inputMode="decimal" aria-label={`Share for ${m.customer_id}`}
                  aria-invalid={!valid(shares[i])}
                  onChange={(e) => setShares(shares.map((s, j) => (j === i ? e.target.value : s)))}
                  className={`${inputClass} w-28 text-right`} style={inputStyle} />
              </td>
              <td className="py-2 pl-3 text-right">
                {valid(shares[i]) ? money(m.owed + moved(m.customer_id) - (cents(shares[i]) || 0) / 100) : "—"}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {split.credits.length > 0 && (
        <div className="space-y-1">
          <p className="text-sm font-medium" style={{ color: "var(--ct-text-primary)" }}>Credits moved with this payment</p>
          <CreditMoves credits={split.credits} />
          {adminOnly && <p className="text-sm" style={{ color: "var(--amber-light)" }}>Only an admin can post this one.</p>}
        </div>
      )}
      <p className="text-sm" role="status"
        style={{ color: !allValid || left || tooMany ? "var(--danger-light)" : "var(--success-light)" }}>
        {!allValid ? "A share must be an amount of zero or more"
          : left > 0 ? `${money(left / 100)} still to share` : left < 0 ? `${money(-left / 100)} too much`
          : tooMany ? "An early termination fee payment goes on one meter" : "The shares add up to the payment"}
      </p>
      {error && <p role="alert" className="text-sm" style={{ color: "var(--danger-light)" }}>{error}</p>}
      <div className="flex gap-2 justify-end">
        <button onClick={onClose} disabled={busy} className={plainButton} style={plainButtonStyle}>Cancel</button>
        <button onClick={post} disabled={busy || !allValid || left !== 0 || tooMany || adminOnly}
          className={mainButton} style={mainButtonStyle}>
          {busy ? "Posting..." : "Post"}
        </button>
      </div>
    </Dialog>
  );
}

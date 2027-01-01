import React, { useEffect, useState } from "react";
import Link from "next/link";
import api from "../utils/api";
import { apiErrorMessage } from "../utils/apiError";
import { cardStyle, controlClass, controlStyle } from "./PriceForecastingLayout";
import SettlementLayout, { ErrorText, headStyle, monthName, muted, rowStyle, runName, useLoadedRuns } from "./SettlementLayout";

export interface Line { name: string; mwh: number | null; amount: number | null; price: number | null }
interface Trade { kind: "dam" | "block"; deal: string; location: string; mwh: number; amount: number; price: number | null; fee: number | null }
export interface Invoice {
  days: number; days_loaded: number;
  month: string; average_buying_rate: number | null;
  excess: Line[]; deficiency: Line[]; ancillary: Line[]; breakup: Line[];
  fees: Record<"credit" | "previous" | "differential" | "due" | "sleeve", number | null>;
  trades: Trade[]; problems: string[]; left_out: string[];
}

export const show = (n: number | null, digits = 2) =>
  n == null ? "—" : n.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
export const amber = { color: "var(--amber-light)" };

export function Section({ title, note, heads, rows }: { title: string; note?: string; heads: string[]; rows: (string | React.ReactNode)[][] }) {
  return (
    <section className="space-y-2">
      <h2 className="text-sm font-semibold" style={{ color: "var(--ct-text-primary)" }}>{title}</h2>
      {note && <p className="text-xs" style={muted}>{note}</p>}
      <div className="rounded-[var(--r-lg)] border overflow-auto" style={cardStyle}>
        <table className="w-full text-sm tabular-nums">
          <thead>
            <tr>{heads.map((h, i) => (
              <th key={h} className={`px-3 py-2 text-xs font-medium ${i ? "text-right" : "text-left"}`} style={headStyle}>{h}</th>
            ))}</tr>
          </thead>
          <tbody>
            {rows.map((r, i) => (
              <tr key={i} className={`border-t ${/^Total|with charges$/.test(String(r[0])) ? "font-semibold" : ""}`} style={rowStyle}>
                {r.map((c, j) => <td key={j} className={`px-3 py-1.5 whitespace-nowrap ${j ? "text-right" : ""}`}>{c}</td>)}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

export function Notes({ title, items }: { title: string; items: string[] }) {
  if (!items.length) return null;
  return (
    <details className="text-sm" style={amber}>
      <summary className="cursor-pointer">{title} ({items.length})</summary>
      <ul className="list-disc pl-5 mt-1 text-xs space-y-0.5">{items.map((p) => <li key={p}>{p}</li>)}</ul>
    </details>
  );
}

/** A settlement page for one month and run, with the month picker and what is missing from it. */
export default function SettlementMonth({ title, subtitle, children }: { title: string; subtitle: string; children: (data: Invoice) => React.ReactNode }) {
  const { runs, error: runsError } = useLoadedRuns();
  const [picked, setPicked] = useState("");
  const [data, setData] = useState<Invoice | null>(null);
  const [error, setError] = useState("");
  const chosen = runs?.find((r) => `${r.month}|${r.run}` === picked) ?? runs?.[0];
  const month = chosen?.month, run = chosen?.run;

  useEffect(() => {
    if (!month || !run) return;
    let current = true;
    setData(null);
    setError("");
    api
      .get<Invoice>("/portfolio/settlement/invoice", { params: { month, run } })
      .then((r) => current && setData(r.data))
      .catch((e) => current && setError(apiErrorMessage(e, "The resettlement could not be worked out.")));
    return () => { current = false; };
  }, [month, run]);

  return (
    <SettlementLayout
      title={title}
      subtitle={subtitle}
      controls={runs && runs.length > 0 && (
        <select aria-label="Month and settlement run" className={controlClass} style={controlStyle}
          value={chosen ? `${chosen.month}|${chosen.run}` : ""} onChange={(e) => setPicked(e.target.value)}>
          {runs.map((r) => (
            <option key={`${r.month}|${r.run}`} value={`${r.month}|${r.run}`}>{monthName(r.month)} · {runName(r.run)}</option>
          ))}
        </select>
      )}
    >
      <ErrorText>{runsError || error}</ErrorText>
      {runs?.length === 0 && (
        <p className="text-sm" style={muted}>
          No ERCOT files are loaded yet. <Link href="/portfolio/settlement/files" className="underline">Load files</Link>
        </p>
      )}
      {!data && !error && !runsError && runs?.length !== 0 && <p className="text-sm" style={muted}>Working out the month…</p>}
      {data && (
        <>
          {data.days_loaded < data.days && (
            <p className="text-sm" style={amber}>Only {data.days_loaded} of {data.days} days are loaded, so these are not full-month figures.</p>
          )}
          {data.trades.length === 0 && (
            <p className="text-sm" style={amber}>
              There are no deals for this month. Add blocks in <Link href="/portfolio/hedging" className="underline">Hedging</Link> and
              hourly day-ahead purchases in <Link href="/portfolio/dam" className="underline">DAM</Link>.
            </p>
          )}
          <Notes title="Figures that could not be worked out" items={data.problems} />
          <Notes title="Deals left out" items={data.left_out} />
          {children(data)}
        </>
      )}
    </SettlementLayout>
  );
}

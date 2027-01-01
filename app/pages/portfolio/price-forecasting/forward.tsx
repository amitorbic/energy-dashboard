import React, { useEffect, useState } from "react";
import api from "../../../utils/api";
import PriceForecastingLayout, { HubSelect, cardStyle, controlClass, controlStyle, money } from "../../../components/PriceForecastingLayout";

const BLOCKS = ["5x16", "wrap", "2x16", "7x8", "7x16", "7x24"] as const;
type Values = Record<(typeof BLOCKS)[number], number | null>;
interface Month { month: string; gas: number | null; prices: Values; heat_rates: Values }
interface Forward { trade_date: string | null; trade_dates: string[]; months: Month[] }

const muted = { color: "var(--ct-text-muted)" };

const monthName = (iso: string) =>
  new Date(`${iso}T00:00:00`).toLocaleDateString("en-US", { month: "short", year: "numeric" });

export default function ForwardPricesPage() {
  const [hub, setHub] = useState("North");
  const [tradeDate, setTradeDate] = useState("");
  const [view, setView] = useState<"prices" | "heat_rates">("prices");
  const [data, setData] = useState<Forward | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let current = true;
    setData(null);
    setError("");
    api
      .get<Forward>("/portfolio/price-forecasting/forward", { params: { hub, trade_date: tradeDate || undefined } })
      .then((r) => current && setData(r.data))
      .catch(() => { if (current) { setData(null); setError("Forward prices could not be loaded."); } });
    return () => { current = false; };
  }, [hub, tradeDate]);

  return (
    <PriceForecastingLayout
      title="Forward Prices"
      subtitle="ICE settlements by delivery month. 5x16 and wrap are ICE's own; the other blocks use the heat rate sheet's formulas."
      controls={
        <>
          <HubSelect hub={hub} onChange={setHub} />
          <select aria-label="Trade date" className={controlClass} style={controlStyle}
            value={data?.trade_date ?? ""} onChange={(e) => setTradeDate(e.target.value)}>
            {data?.trade_dates.map((d) => <option key={d} value={d}>Traded {d}</option>)}
          </select>
          <select aria-label="Show" className={controlClass} style={controlStyle}
            value={view} onChange={(e) => setView(e.target.value as typeof view)}>
            <option value="prices">Prices ($/MWh)</option>
            <option value="heat_rates">Heat rates</option>
          </select>
        </>
      }
    >
      {error && <p className="text-sm" style={{ color: "var(--danger-light)" }}>{error}</p>}
      {!data && !error && <p className="text-sm" style={muted}>Loading…</p>}
      {data && !data.trade_date && <p className="text-sm" style={muted}>No forward prices loaded yet.</p>}
      {data?.trade_date && (
        <div className="rounded-[var(--r-lg)] border overflow-auto max-h-[70vh]" style={cardStyle}>
          <table className="w-full text-sm tabular-nums">
            <thead>
              <tr>
                {["Month", "Gas ($/MMBtu)", ...BLOCKS].map((h, i) => (
                  <th key={h} className={`sticky top-0 px-3 py-2 text-xs font-medium ${i ? "text-right" : "text-left"}`}
                    style={{ background: "var(--ct-surface-hover)", color: "var(--ct-text-secondary)" }}>{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {data.months.map((m) => (
                <tr key={m.month} className="border-t" style={{ borderColor: "var(--ct-border-subtle)", color: "var(--ct-text-primary)" }}>
                  <td className="px-3 py-1.5 whitespace-nowrap">{monthName(m.month)}</td>
                  <td className="px-3 py-1.5 text-right">{m.gas == null ? "—" : m.gas.toFixed(3)}</td>
                  {BLOCKS.map((b) => <td key={b} className="px-3 py-1.5 text-right">{money(m[view][b])}</td>)}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </PriceForecastingLayout>
  );
}

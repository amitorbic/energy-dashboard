import React, { useEffect, useState } from "react";
import Link from "next/link";
import api from "../../../utils/api";
import { apiErrorMessage } from "../../../utils/apiError";
import { cardStyle, controlClass, controlStyle } from "../../../components/PriceForecastingLayout";
import SettlementLayout, { ErrorText, headStyle, monthName, muted, rowStyle, runName, useLoadedRuns } from "../../../components/SettlementLayout";

interface Charge {
  name: string; unit: string; description: string | null; month_total: "sum" | "average";
  value: number | null; days_used: number; problem: string | null;
  days: { date: string; value: number | null }[];
}
interface Charges { days: number; days_loaded: number; charges: Charge[] }

const show = (n: number | null, unit: string) => {
  if (n == null) return "—";
  const digits = unit === "$/MWh" ? 4 : 2;
  return n.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
};

export default function ChargesPage() {
  const { runs, error: runsError } = useLoadedRuns();
  const [picked, setPicked] = useState("");
  const [data, setData] = useState<Charges | null>(null);
  const [error, setError] = useState("");
  const [open, setOpen] = useState("");
  const chosen = runs?.find((r) => `${r.month}|${r.run}` === picked) ?? runs?.[0];
  const month = chosen?.month, run = chosen?.run;

  useEffect(() => {
    if (!month || !run) return;
    let current = true;
    setData(null);
    setError("");
    api
      .get<Charges>("/portfolio/settlement/charges", { params: { month, run } })
      .then((r) => current && setData(r.data))
      .catch((e) => current && setError(apiErrorMessage(e, "The charges could not be worked out.")));
    return () => { current = false; };
  }, [month, run]);

  return (
    <SettlementLayout
      title="Charges"
      subtitle="Worked out from the loaded ERCOT files with the formulas on the Formulas page."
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
      {data && data.days_loaded < data.days && (
        <p className="text-sm" style={{ color: "var(--amber-light)" }}>
          Only {data.days_loaded} of {data.days} days are loaded, so these are not full-month figures.
        </p>
      )}
      {data && (
        <div className="rounded-[var(--r-lg)] border overflow-auto" style={cardStyle}>
          <table className="w-full text-sm tabular-nums">
            <thead>
              <tr>
                {["Charge", "Month", "Unit", "Made from", "Days"].map((h) => (
                  <th key={h} className={`px-3 py-2 text-xs font-medium ${h === "Month" ? "text-right" : "text-left"}`} style={headStyle}>{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {data.charges.map((c) => (
                <React.Fragment key={c.name}>
                  <tr className="border-t" style={rowStyle}>
                    <td className="px-3 py-1.5">
                      <button type="button" className="text-left hover:underline" aria-expanded={open === c.name}
                        onClick={() => setOpen(open === c.name ? "" : c.name)}>{c.name}</button>
                      {c.problem && <p className="text-xs" style={{ color: "var(--amber-light)" }}>{c.problem}</p>}
                    </td>
                    <td className="px-3 py-1.5 text-right">{show(c.value, c.unit)}</td>
                    <td className="px-3 py-1.5" style={muted}>{c.unit}</td>
                    <td className="px-3 py-1.5" style={muted}>{c.month_total === "sum" ? "Total" : "Average"}</td>
                    <td className="px-3 py-1.5 whitespace-nowrap" style={c.days_used < data.days ? { color: "var(--amber-light)" } : muted}>
                      {c.days_used} of {data.days}
                    </td>
                  </tr>
                  {open === c.name && (
                    <tr style={rowStyle}>
                      <td colSpan={5} className="px-3 pb-3">
                        {c.description && <p className="text-xs mb-2" style={muted}>{c.description}</p>}
                        <div className="grid grid-cols-2 md:grid-cols-4 xl:grid-cols-6 gap-x-6 gap-y-1 text-xs">
                          {c.days.map((d) => (
                            <div key={d.date} className="flex justify-between gap-2">
                              <span className="whitespace-nowrap" style={muted}>{d.date}</span><span>{show(d.value, c.unit)}</span>
                            </div>
                          ))}
                        </div>
                      </td>
                    </tr>
                  )}
                </React.Fragment>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </SettlementLayout>
  );
}

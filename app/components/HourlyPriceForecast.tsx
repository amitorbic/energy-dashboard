import React, { useEffect, useState } from "react";
import { CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import api from "../utils/api";
import PriceForecastingLayout, { PointSelect, cardStyle, controlClass, controlStyle, money, pointName } from "./PriceForecastingLayout";

interface Hour { hour_ending: number; forecast: number; actual: number | null }
interface Summary { hours: number; avg_forecast: number; avg_actual: number; avg_miss: number }
interface Hourly {
  date: string | null;
  first_date: string | null;
  last_date: string | null;
  hours: Hour[];
  day: Summary | null;
  years: (Summary & { year: string })[];
}

const muted = { color: "var(--ct-text-muted)" };
const primary = { color: "var(--ct-text-primary)" };

/** "$12.30", with the minus sign before the dollar sign. */
const dollars = (v: number | null | undefined) =>
  v != null && v < 0 ? `-$${money(-v)}` : `$${money(v)}`;

function Tile({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-[var(--r-lg)] border p-4" style={cardStyle}>
      <p className="text-xs" style={muted}>{label}</p>
      <p className="text-2xl font-bold mt-1" style={primary}>{value}</p>
    </div>
  );
}

function Table({ heads, rows }: { heads: string[]; rows: string[][] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm tabular-nums">
        <thead>
          <tr style={muted}>
            {heads.map((h, i) => <th key={h} className={`px-3 py-2 text-xs font-medium ${i ? "text-right" : "text-left"}`}>{h}</th>)}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r[0]} className="border-t" style={{ borderColor: "var(--ct-border-subtle)", ...primary }}>
              {r.map((v, i) => <td key={i} className={`px-3 py-1.5 ${i ? "text-right" : "text-left"}`}>{v}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default function HourlyPriceForecast({ market }: { market: "dam" | "rtm" }) {
  const name = market.toUpperCase();
  const [point, setPoint] = useState("HB_NORTH");
  const [date, setDate] = useState("");
  const [data, setData] = useState<Hourly | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let current = true;
    setData(null);
    setError("");
    api
      .get<Hourly>("/portfolio/price-forecasting/hourly", { params: { market, point, date: date || undefined } })
      .then((r) => current && setData(r.data))
      .catch(() => { if (current) { setData(null); setError("The forecast could not be loaded."); } });
    return () => { current = false; };
  }, [market, point, date]);

  return (
    <PriceForecastingLayout
      title={market === "dam" ? "Day-Ahead (DAM) Forecast" : "Real-Time (RTM) Forecast"}
      subtitle="Hourly, $/MWh. Made the morning before the delivery day, before day-ahead offers close."
      controls={
        <>
          <PointSelect point={point} onChange={setPoint} />
          <input
            type="date" aria-label="Delivery date" className={controlClass} style={controlStyle}
            value={date || data?.date || ""} min={data?.first_date ?? undefined} max={data?.last_date ?? undefined}
            onChange={(e) => setDate(e.target.value)}
          />
        </>
      }
    >
      {error && <p className="text-sm" style={{ color: "var(--danger-light)" }}>{error}</p>}
      {!data && !error && <p className="text-sm" style={muted}>Loading…</p>}
      {data && !data.last_date && <p className="text-sm" style={muted}>No {name} forecasts for {pointName(point)} yet.</p>}
      {data?.last_date && (
        <>
          <p className="text-xs" style={muted}>Forecasts available from {data.first_date} to {data.last_date}.</p>
          {data.hours.length === 0 ? (
            <p className="text-sm" style={muted}>No forecast for {data.date}.</p>
          ) : (
            <>
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
                <Tile label="Average forecast" value={dollars(data.day?.avg_forecast)} />
                <Tile label="Average actual" value={dollars(data.day?.avg_actual)} />
                <Tile label="Average hourly miss" value={dollars(data.day?.avg_miss)} />
              </div>
              <div className="rounded-[var(--r-lg)] border p-4" style={cardStyle}>
                <h2 className="text-sm font-semibold mb-3" style={primary}>{name} {pointName(point)}, {data.date}</h2>
                <div className="h-72">
                  <ResponsiveContainer width="100%" height="100%">
                    <LineChart data={data.hours} margin={{ top: 8, right: 16, left: 0, bottom: 0 }}>
                      <CartesianGrid vertical={false} stroke="var(--ct-border-subtle)" />
                      <XAxis dataKey="hour_ending" tick={{ fontSize: 11, fill: "var(--ct-text-muted)" }} tickLine={false} />
                      <YAxis tick={{ fontSize: 11, fill: "var(--ct-text-muted)" }} tickLine={false} axisLine={false} tickFormatter={(v) => (v < 0 ? `-$${-v}` : `$${v}`)} width={56} />
                      <Tooltip
                        formatter={(v) => dollars(Number(v))} labelFormatter={(h) => `Hour ending ${h}`}
                        contentStyle={{ fontSize: 12, ...cardStyle }} itemStyle={primary}
                      />
                      <Legend formatter={(v) => <span className="text-xs" style={{ color: "var(--ct-text-secondary)" }}>{v}</span>} />
                      <Line name="Forecast" dataKey="forecast" stroke="var(--accent-light)" strokeWidth={2} dot={false} isAnimationActive={false} />
                      <Line name="Actual" dataKey="actual" stroke="var(--amber-light)" strokeWidth={2} dot={false} isAnimationActive={false} />
                    </LineChart>
                  </ResponsiveContainer>
                </div>
              </div>
              <div className="rounded-[var(--r-lg)] border p-4" style={cardStyle}>
                <h2 className="text-sm font-semibold mb-2" style={primary}>By hour</h2>
                <Table
                  heads={["Hour ending", "Forecast", "Actual", "Difference"]}
                  rows={data.hours.map((h) => [
                    String(h.hour_ending), money(h.forecast), money(h.actual),
                    h.actual == null ? "—" : money(h.forecast - h.actual),
                  ])}
                />
              </div>
            </>
          )}
          <div className="rounded-[var(--r-lg)] border p-4" style={cardStyle}>
            <h2 className="text-sm font-semibold" style={primary}>Back-test by year</h2>
            <p className="text-xs mt-0.5 mb-2" style={muted}>Every day forecast using only what was known the morning before.</p>
            <Table
              heads={["Year", "Average forecast", "Average actual", "Average hourly miss"]}
              rows={data.years.map((y) => [y.year, money(y.avg_forecast), money(y.avg_actual), money(y.avg_miss)])}
            />
          </div>
        </>
      )}
    </PriceForecastingLayout>
  );
}

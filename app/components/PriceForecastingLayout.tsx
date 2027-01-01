import React from "react";
import Layout from "./Layout";
import SectionNav from "./SectionNav";

const LINKS = [
  { label: "DAM", href: "/portfolio/price-forecasting/dam" },
  { label: "RTM", href: "/portfolio/price-forecasting/rtm" },
  { label: "Forward Prices", href: "/portfolio/price-forecasting/forward" },
];

export const HUBS = ["North", "Houston", "South", "West"];

/** ERCOT settlement points with a DAM and RTM forecast. */
export const POINTS: Record<string, Record<string, string>> = {
  Hubs: { HB_NORTH: "North Hub", HB_HOUSTON: "Houston Hub", HB_SOUTH: "South Hub", HB_WEST: "West Hub" },
  "Load zones": {
    LZ_NORTH: "North Load Zone", LZ_HOUSTON: "Houston Load Zone", LZ_SOUTH: "South Load Zone", LZ_WEST: "West Load Zone",
    LZ_AEN: "AEN Load Zone", LZ_CPS: "CPS Load Zone", LZ_LCRA: "LCRA Load Zone", LZ_RAYBN: "Rayburn Load Zone",
  },
};
export const pointName = (point: string) => ({ ...POINTS.Hubs, ...POINTS["Load zones"] })[point];

export const controlClass =
  "text-sm border rounded-[var(--r-lg)] px-3 py-2 outline-none focus:border-[var(--accent-light)]";
export const controlStyle = {
  background: "var(--ct-surface)",
  borderColor: "var(--ct-border-default)",
  color: "var(--ct-text-primary)",
};
export const cardStyle = { background: "var(--ct-surface)", borderColor: "var(--ct-border-default)" };

export const money = (n: number | null | undefined) =>
  n == null ? "—" : n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

export function HubSelect({ hub, onChange }: { hub: string; onChange: (hub: string) => void }) {
  return (
    <select aria-label="Hub" value={hub} onChange={(e) => onChange(e.target.value)} className={controlClass} style={controlStyle}>
      {HUBS.map((h) => <option key={h} value={h}>{h} Hub</option>)}
    </select>
  );
}

export function PointSelect({ point, onChange }: { point: string; onChange: (point: string) => void }) {
  return (
    <select aria-label="Hub or load zone" value={point} onChange={(e) => onChange(e.target.value)} className={controlClass} style={controlStyle}>
      {Object.entries(POINTS).map(([group, points]) => (
        <optgroup key={group} label={group}>
          {Object.entries(points).map(([id, name]) => <option key={id} value={id}>{name}</option>)}
        </optgroup>
      ))}
    </select>
  );
}

interface Props {
  title: string;
  subtitle: string;
  controls: React.ReactNode;
  children: React.ReactNode;
}

export default function PriceForecastingLayout({ title, subtitle, controls, children }: Props) {
  return (
    <Layout title={`Price Forecasting · ${title}`}>
      <div className="flex flex-col md:flex-row gap-0 -mx-6 -mt-6 min-h-full">
        <SectionNav title="Price Forecasting" links={LINKS} />
        <div className="flex-1 p-4 md:p-6 min-w-0 space-y-6">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h1 className="text-xl font-bold" style={{ color: "var(--ct-text-primary)" }}>{title}</h1>
              <p className="text-xs mt-0.5" style={{ color: "var(--ct-text-muted)" }}>{subtitle}</p>
            </div>
            <div className="flex flex-wrap items-center gap-3">{controls}</div>
          </div>
          {children}
        </div>
      </div>
    </Layout>
  );
}

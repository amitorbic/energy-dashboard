import { useEffect, useMemo, useRef, useState } from "react";
import PastDueLayout from "../../../components/PastDueLayout";
import api from "../../../utils/api";
import { apiErrorMessage } from "../../../utils/apiError";
import { Col, ErrorBox, Loading, Panel, Stats, Table, label, money, pct } from "../../../components/ReportBits";

interface Buckets {
  line_count: number;
  total_due: number;
  current_due: number;
  aging_0_30: number;
  aging_31_60: number;
  aging_61_90: number;
  aging_90_plus: number;
}
interface TrackRow extends Buckets { track: string }
interface SegmentRow extends Buckets { segment: string }
interface TrendPoint extends Buckets {
  as_of: string;
  source: string;
  has_61_90: boolean;
  past_due: number;
}
interface AgingReport {
  latest: { as_of: string; source: string; filename: string | null; has_61_90: boolean } | null;
  by_track: TrackRow[];
  by_segment: SegmentRow[];
  trend: TrendPoint[];
}

const RANGES = [
  { key: "52", label: "1 year", weeks: 52 },
  { key: "104", label: "2 years", weeks: 104 },
  { key: "all", label: "All", weeks: 0 },
] as const;

function bucketCols<T extends Buckets>(first: Col<T>, full: boolean): Col<T>[] {
  const cols: Col<T>[] = [
    first,
    { head: "Lines", right: true, cell: (r) => r.line_count.toLocaleString() },
    { head: "Current", right: true, cell: (r) => money(r.current_due) },
    { head: "1–30", right: true, cell: (r) => money(r.aging_0_30) },
    { head: full ? "31–60" : "31+", right: true, cell: (r) => money(r.aging_31_60) },
  ];
  if (full) {
    cols.push(
      { head: "61–90", right: true, cell: (r) => money(r.aging_61_90) },
      { head: "90+", right: true, cell: (r) => money(r.aging_90_plus) },
    );
  }
  cols.push(
    { head: "Total", right: true, cell: (r) => <b>{money(r.total_due)}</b> },
    { head: "Past due", right: true, cell: (r) => pct(r.total_due - r.current_due, r.total_due) },
  );
  return cols;
}

function sum<T extends Buckets>(rows: T[]): Buckets {
  return rows.reduce<Buckets>(
    (a, r) => ({
      line_count: a.line_count + r.line_count,
      total_due: a.total_due + r.total_due,
      current_due: a.current_due + r.current_due,
      aging_0_30: a.aging_0_30 + r.aging_0_30,
      aging_31_60: a.aging_31_60 + r.aging_31_60,
      aging_61_90: a.aging_61_90 + r.aging_61_90,
      aging_90_plus: a.aging_90_plus + r.aging_90_plus,
    }),
    { line_count: 0, total_due: 0, current_due: 0, aging_0_30: 0, aging_31_60: 0, aging_61_90: 0, aging_90_plus: 0 },
  );
}

// ── Weekly past-due line (one series: no legend; hover crosshair + tooltip) ──
function TrendChart({ points }: { points: TrendPoint[] }) {
  const W = 900, H = 260, L = 64, R = 12, T = 12, B = 28;
  const [hover, setHover] = useState<number | null>(null);
  const svgRef = useRef<SVGSVGElement>(null);

  const max = Math.max(1, ...points.map((p) => p.past_due));
  const step = niceStep(max / 4);
  const top = Math.ceil(max / step) * step;
  const x = (i: number) => L + (points.length > 1 ? (i / (points.length - 1)) * (W - L - R) : 0);
  const y = (v: number) => T + (1 - v / top) * (H - T - B);
  const path = points.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p.past_due).toFixed(1)}`).join("");

  // One x label per year (or per quarter on short ranges).
  const ticks: { i: number; text: string }[] = [];
  const byQuarter = points.length <= 60;
  points.forEach((p, i) => {
    const d = p.as_of.slice(0, 7);
    const prev = i ? points[i - 1].as_of.slice(0, 7) : "";
    const m = Number(d.slice(5));
    if (byQuarter ? d !== prev && (m - 1) % 3 === 0 : d.slice(0, 4) !== prev.slice(0, 4))
      ticks.push({ i, text: byQuarter ? `${d.slice(0, 4)}-${d.slice(5)}` : d.slice(0, 4) });
  });

  const onMove = (e: React.MouseEvent<SVGSVGElement>) => {
    const box = svgRef.current?.getBoundingClientRect();
    if (!box || !points.length) return;
    const px = ((e.clientX - box.left) / box.width) * W;
    const i = Math.round(((px - L) / (W - L - R)) * (points.length - 1));
    setHover(Math.max(0, Math.min(points.length - 1, i)));
  };

  const hp = hover != null ? points[hover] : null;
  return (
    <div className="relative">
      <svg
        ref={svgRef}
        viewBox={`0 0 ${W} ${H}`}
        className="w-full h-auto select-none"
        onMouseMove={onMove}
        onMouseLeave={() => setHover(null)}
        role="img"
        aria-label="Past-due dollars by week"
      >
        {[0, 1, 2, 3, 4].map((k) => {
          const v = (top / 4) * k;
          return (
            <g key={k}>
              <line x1={L} x2={W - R} y1={y(v)} y2={y(v)} stroke="var(--ct-border-subtle)" strokeWidth={1} />
              <text x={L - 8} y={y(v) + 4} textAnchor="end" fontSize={11} fill="var(--ct-text-muted)">
                {money(v)}
              </text>
            </g>
          );
        })}
        {ticks.map((t) => (
          <text key={t.i} x={x(t.i)} y={H - 8} textAnchor="middle" fontSize={11} fill="var(--ct-text-muted)">
            {t.text}
          </text>
        ))}
        <path d={path} fill="none" stroke="var(--info-light)" strokeWidth={2} strokeLinejoin="round" />
        {hp && hover != null && (
          <g>
            <line x1={x(hover)} x2={x(hover)} y1={T} y2={H - B} stroke="var(--ct-text-muted)" strokeWidth={1} strokeDasharray="3 3" />
            <circle cx={x(hover)} cy={y(hp.past_due)} r={4} fill="var(--info-light)" stroke="var(--ct-surface)" strokeWidth={2} />
          </g>
        )}
      </svg>
      {hp && hover != null && (
        <div
          className="pointer-events-none absolute top-2 rounded-[var(--r-md)] border px-3 py-2 text-xs shadow-sm"
          style={{
            left: `${(x(hover) / W) * 100}%`,
            transform: hover > points.length / 2 ? "translateX(calc(-100% - 12px))" : "translateX(12px)",
            background: "var(--ct-surface)",
            borderColor: "var(--ct-border-default)",
            color: "var(--ct-text-primary)",
          }}
        >
          <p className="font-medium mb-1">Week of {hp.as_of}</p>
          <p>Past due <b>{money(hp.past_due)}</b></p>
          <p style={{ color: "var(--ct-text-secondary)" }}>Total owed {money(hp.total_due)}</p>
          <p style={{ color: "var(--ct-text-secondary)" }}>{hp.line_count.toLocaleString()} lines · {hp.source === "UPLOAD" ? "uploaded" : "history"}</p>
        </div>
      )}
    </div>
  );
}

function niceStep(raw: number) {
  const p = Math.pow(10, Math.floor(Math.log10(Math.max(raw, 1))));
  const n = raw / p;
  return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * p;
}

export default function AgingReportPage() {
  const [data, setData] = useState<AgingReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [range, setRange] = useState<(typeof RANGES)[number]["key"]>("104");

  useEffect(() => {
    api
      .get("/collections/reports/aging-history")
      .then((r) => setData(r.data))
      .catch((e) => setError(apiErrorMessage(e, "Failed to load the aging report")));
  }, []);

  const points = useMemo(() => {
    if (!data) return [];
    const w = RANGES.find((r) => r.key === range)?.weeks ?? 0;
    return w ? data.trend.slice(-w) : data.trend;
  }, [data, range]);

  const full = data?.latest?.has_61_90 ?? true;
  const totals = data ? sum(data.by_track) : null;
  const prev = data && data.trend.length > 1 ? data.trend[data.trend.length - 2] : null;
  const last = data && data.trend.length ? data.trend[data.trend.length - 1] : null;

  return (
    <PastDueLayout title="Aging Report">
      {error && <ErrorBox msg={error} />}
      {!data && !error && <Loading />}
      {data && !data.latest && (
        <Panel title="Aging report">
          <p className="text-sm" style={{ color: "var(--ct-text-muted)" }}>
            No AR sheet has been imported yet. Import one under “Import AR Sheet”.
          </p>
        </Panel>
      )}
      {data?.latest && totals && (
        <>
          <p className="text-xs mb-3" style={{ color: "var(--ct-text-muted)" }}>
            From the AR sheet for the week of <b>{data.latest.as_of}</b>
            {data.latest.filename ? ` (${data.latest.filename})` : ""} · uses the sheet’s own aging columns.
          </p>
          <Stats
            items={[
              { label: "Total owed", value: money(totals.total_due) },
              { label: "Past due", value: money(totals.total_due - totals.current_due), tone: "var(--danger-light)" },
              { label: "Not yet due", value: money(totals.current_due) },
              {
                label: "Past due vs last week",
                value:
                  prev && last
                    ? `${last.past_due >= prev.past_due ? "▲" : "▼"} ${money(Math.abs(last.past_due - prev.past_due))}`
                    : "—",
                tone: prev && last && last.past_due > prev.past_due ? "var(--danger-light)" : "var(--success-light)",
              },
            ]}
          />

          <Panel
            title="Past due by week"
            note="Past due = total owed minus the amount not yet due. Hover for each week."
          >
            <div className="flex gap-1 mb-3">
              {RANGES.map((r) => (
                <button
                  key={r.key}
                  onClick={() => setRange(r.key)}
                  className="px-3 py-1 rounded-[var(--r-md)] text-xs border"
                  style={{
                    borderColor: "var(--ct-border-default)",
                    background: range === r.key ? "var(--ct-surface-hover)" : "transparent",
                    color: range === r.key ? "var(--ct-text-primary)" : "var(--ct-text-muted)",
                    fontWeight: range === r.key ? 600 : 400,
                  }}
                >
                  {r.label}
                </button>
              ))}
              <span className="ml-auto text-xs self-center" style={{ color: "var(--ct-text-muted)" }}>
                {points.length} weeks · {points[0]?.as_of} → {points[points.length - 1]?.as_of}
              </span>
            </div>
            <TrendChart points={points} />
          </Panel>

          <Panel
            title="By track"
            note={
              full
                ? undefined
                : "This week’s sheet stops at a 31–60 column, so everything older than 30 days is shown as 31+."
            }
          >
            <Table<TrackRow>
              cols={bucketCols<TrackRow>({ head: "Track", cell: (r) => label(r.track) }, full)}
              rows={data.by_track}
              rowKey={(r) => r.track}
            />
          </Panel>

          <Panel title="By customer type" note="Customer type is read from the customer name.">
            <Table<SegmentRow>
              cols={bucketCols<SegmentRow>({ head: "Customer type", cell: (r) => label(r.segment) }, full)}
              rows={data.by_segment}
              rowKey={(r) => r.segment}
            />
          </Panel>
        </>
      )}
    </PastDueLayout>
  );
}

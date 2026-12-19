import React, { Fragment } from "react";

// Shared pieces for the Past Due report pages (ARR exposure, aging, ETF).

export const money = (n: number | null | undefined, digits = 0) =>
  new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: digits,
    minimumFractionDigits: digits,
  }).format(n ?? 0);

export const pct = (part: number, whole: number) =>
  whole > 0 ? `${Math.round((part / whole) * 100)}%` : "—";

export const label = (s: string | null | undefined) =>
  (s ?? "")
    .toLowerCase()
    .split("_")
    .map((w) => (w ? w[0].toUpperCase() + w.slice(1) : w))
    .join(" ");

export function Panel({
  title,
  note,
  tour,
  children,
}: {
  title: string;
  note?: React.ReactNode;
  /** Name the guided tour (PastDueTour) points at. */
  tour?: string;
  children: React.ReactNode;
}) {
  return (
    <section
      data-tour={tour}
      className="rounded-[var(--r-lg)] border px-4 md:px-5 py-4 mb-5"
      style={{ background: "var(--ct-surface)", borderColor: "var(--ct-border-default)" }}
    >
      <div className="mb-3">
        <h2 className="text-sm font-medium" style={{ color: "var(--ct-text-secondary)" }}>
          {title}
        </h2>
        {note && (
          <p className="text-xs mt-0.5" style={{ color: "var(--ct-text-muted)" }}>
            {note}
          </p>
        )}
      </div>
      {children}
    </section>
  );
}

export function Stats({ items, tour }: { items: { label: string; value: React.ReactNode; tone?: string }[]; tour?: string }) {
  return (
    <div className="@container mb-5" data-tour={tour}>
      <div className="grid grid-cols-2 @lg:grid-cols-4 gap-3">
        {items.map((s) => (
          <div
            key={s.label}
            className="rounded-[var(--r-lg)] border px-3 py-3"
            style={{ background: "var(--ct-surface)", borderColor: "var(--ct-border-default)" }}
          >
            <p className="text-xs mb-1 leading-tight" style={{ color: "var(--ct-text-muted)" }}>
              {s.label}
            </p>
            <p
              className="text-lg font-semibold whitespace-nowrap"
              style={{ color: s.tone ?? "var(--ct-text-primary)" }}
            >
              {s.value}
            </p>
          </div>
        ))}
      </div>
    </div>
  );
}

export interface Col<T> {
  head: string;
  cell: (row: T) => React.ReactNode;
  right?: boolean;
}

export function Table<T>({
  cols,
  rows,
  rowKey,
  foot,
  onRow,
  expand,
  empty = "Nothing to show",
}: {
  cols: Col<T>[];
  rows: T[];
  rowKey: (row: T, i: number) => string | number;
  foot?: React.ReactNode[];
  onRow?: (row: T) => void;
  /** Full-width content under a row (null = none). */
  expand?: (row: T) => React.ReactNode;
  empty?: string;
}) {
  if (!rows.length)
    return (
      <p className="py-6 text-center text-sm" style={{ color: "var(--ct-text-muted)" }}>
        {empty}
      </p>
    );
  return (
    <div className="overflow-x-auto">
      <table className="stack-on-phone w-full text-xs">
        <thead>
          <tr className="uppercase tracking-wide" style={{ color: "var(--ct-text-muted)" }}>
            {cols.map((c) => (
              <th key={c.head} className={`py-1 pr-4 font-medium ${c.right ? "text-right" : "text-left"}`}>
                {c.head}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y" style={{ borderColor: "var(--ct-border-subtle)" }}>
          {rows.map((r, i) => {
            const more = expand?.(r);
            return (
            <Fragment key={rowKey(r, i)}>
            <tr
              onClick={onRow ? () => onRow(r) : undefined}
              className={onRow ? "cursor-pointer hover:bg-[var(--ct-surface-hover)]" : undefined}
            >
              {cols.map((c) => (
                <td
                  key={c.head}
                  data-label={c.head}
                  data-short={c.right || undefined}
                  className={`py-2 pr-4 ${c.right ? "text-right tabular-nums" : ""}`}
                  style={{ color: "var(--ct-text-primary)" }}
                >
                  {c.cell(r)}
                </td>
              ))}
            </tr>
            {more && (
              <tr>
                <td colSpan={cols.length} className="pb-3">{more}</td>
              </tr>
            )}
            </Fragment>
            );
          })}
        </tbody>
        {foot && (
          <tfoot>
            <tr className="font-semibold" style={{ color: "var(--ct-text-primary)" }}>
              {foot.map((f, i) => (
                <td key={i} data-label={cols[i]?.head} data-short={cols[i]?.right || undefined} className={`py-2 pr-4 border-t ${cols[i]?.right ? "text-right tabular-nums" : ""}`} style={{ borderColor: "var(--ct-border-default)" }}>
                  {f}
                </td>
              ))}
            </tr>
          </tfoot>
        )}
      </table>
    </div>
  );
}

export function ErrorBox({ msg }: { msg: string }) {
  return (
    <div
      className="mb-4 rounded-[var(--r-lg)] border px-4 py-3 text-sm"
      style={{ background: "var(--danger-light-tint)", borderColor: "var(--danger-light-tint)", color: "var(--danger-light)" }}
    >
      {msg}
    </div>
  );
}

export function Loading() {
  return (
    <p className="py-12 text-center text-sm" style={{ color: "var(--ct-text-muted)" }}>
      Loading…
    </p>
  );
}

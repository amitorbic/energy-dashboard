import React, { useCallback, useEffect, useState } from "react";
import Layout from "./Layout";
import SectionNav from "./SectionNav";
import api from "../utils/api";
import { apiErrorMessage } from "../utils/apiError";
import { isAdmin } from "../utils/auth";

const LINKS = [
  { label: "Charges", href: "/portfolio/settlement" },
  { label: "Resettlement", href: "/portfolio/settlement/invoice" },
  { label: "Deals Used", href: "/portfolio/settlement/deals" },
  { label: "Load Files", href: "/portfolio/settlement/files" },
  { label: "Formulas", href: "/portfolio/settlement/formulas" },
  { label: "ERCOT Codes", href: "/portfolio/settlement/codes" },
];

export const muted = { color: "var(--ct-text-muted)" };
export const headStyle = { background: "var(--ct-surface-hover)", color: "var(--ct-text-secondary)" };
export const rowStyle = { borderColor: "var(--ct-border-subtle)", color: "var(--ct-text-primary)" };
export const primaryButton = "px-4 py-2 text-sm rounded-[var(--r-sm)] font-medium disabled:opacity-50";
export const primaryStyle = { background: "var(--accent-light)", color: "var(--accent-light-on-solid)" };

interface Coverage { loaded: number; missing: number[] }
export interface LoadedRun { month: string; run: string; days: number; own: Coverage; market: Coverage }

export const monthName = (month: string) =>
  new Date(`${month}-01T00:00:00`).toLocaleDateString("en-US", { month: "long", year: "numeric" });
export const runName = (run: string) => run.replace(/_/g, " ");

/** The signed-in role is in the browser only, so it is read after the page is drawn. */
export function useIsAdmin() {
  const [admin, setAdmin] = useState(false);
  useEffect(() => setAdmin(isAdmin()), []);
  return admin;
}

export function useLoadedRuns() {
  const [runs, setRuns] = useState<LoadedRun[] | null>(null);
  const [error, setError] = useState("");
  const reload = useCallback(() => {
    setError("");
    return api
      .get<LoadedRun[]>("/portfolio/settlement/loaded")
      .then((r) => setRuns(r.data))
      .catch((e) => setError(apiErrorMessage(e, "The loaded months could not be read.")));
  }, []);
  useEffect(() => { reload(); }, [reload]);
  return { runs, error, reload };
}

export function ErrorText({ children }: { children: React.ReactNode }) {
  return children ? <p role="alert" className="text-sm" style={{ color: "var(--danger-light)" }}>{children}</p> : null;
}

interface Props { title: string; subtitle: string; controls?: React.ReactNode; children: React.ReactNode }

export default function SettlementLayout({ title, subtitle, controls, children }: Props) {
  return (
    <Layout title={`Shadow Settlement · ${title}`}>
      <div className="flex flex-col md:flex-row gap-0 -mx-6 -mt-6 min-h-full">
        <SectionNav title="Shadow Settlement" links={LINKS} />
        <div className="flex-1 p-4 md:p-6 min-w-0 space-y-6">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h1 className="text-xl font-bold" style={{ color: "var(--ct-text-primary)" }}>{title}</h1>
              <p className="text-xs mt-0.5" style={muted}>{subtitle}</p>
            </div>
            <div className="flex flex-wrap items-center gap-3">{controls}</div>
          </div>
          {children}
        </div>
      </div>
    </Layout>
  );
}

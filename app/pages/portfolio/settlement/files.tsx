import React, { useState } from "react";
import api from "../../../utils/api";
import { apiErrorMessage } from "../../../utils/apiError";
import { cardStyle } from "../../../components/PriceForecastingLayout";
import SettlementLayout, {
  ErrorText, headStyle, LoadedRun, monthName, muted, primaryButton, primaryStyle, rowStyle, runName, useIsAdmin, useLoadedRuns,
} from "../../../components/SettlementLayout";

interface Result {
  file: string; error?: string; date?: string; run?: string; own?: boolean;
  items?: number; new_codes?: number; replaced?: boolean; not_read?: string[];
  actual_load?: { with_losses?: number; without_losses?: number }; // MWh of the day
}

function resultText(r: Result) {
  if (r.error) return r.error;
  const parts = [`${r.date} · ${runName(r.run ?? "")} · ${r.own ? "our own" : "market"} · ${r.items?.toLocaleString("en-US")} items`];
  if (r.new_codes) parts.push(`${r.new_codes.toLocaleString("en-US")} new codes`);
  if (r.replaced) parts.push("replaced the earlier load");
  const mwh = (n: number) => n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  if (r.actual_load?.with_losses !== undefined) parts.push(`Actual load with losses ${mwh(r.actual_load.with_losses)} MWh`);
  if (r.actual_load?.without_losses !== undefined) parts.push(`without losses ${mwh(r.actual_load.without_losses)} MWh`);
  if (r.not_read?.length) parts.push(`not read: ${r.not_read.join(", ")}`);
  return parts.join(" · ");
}

export default function LoadFilesPage() {
  const { runs, error, reload } = useLoadedRuns();
  const admin = useIsAdmin();
  const [files, setFiles] = useState<File[]>([]);
  const [results, setResults] = useState<Result[]>([]);
  const [busy, setBusy] = useState(false);
  const [round, setRound] = useState(0); // a new picker after each load, so the same files can be chosen again
  const [removing, setRemoving] = useState("");
  const [removeError, setRemoveError] = useState("");
  const failed = results.filter((r) => r.error).length;

  // One ZIP at a time: a month is 60 or more files, and one bad file must not stop the others.
  const load = async () => {
    setBusy(true);
    setResults([]);
    for (const file of files) {
      const form = new FormData();
      form.append("file", file);
      let result: Result;
      try {
        result = (await api.post<Result>("/portfolio/settlement/files", form, { headers: { "Content-Type": "multipart/form-data" } })).data;
      } catch (e) {
        result = { file: file.name, error: apiErrorMessage(e, "The file could not be loaded.") };
      }
      setResults((r) => [...r, result]);
    }
    setFiles([]);
    setRound((n) => n + 1);
    setBusy(false);
    reload();
  };

  const remove = async (r: LoadedRun) => {
    setRemoveError("");
    if (!window.confirm(`Remove ${monthName(r.month)} · ${runName(r.run)} from Shadow Settlement? You would have to load the files again to get it back. The Actual load on the Position page stays.`)) return;
    setRemoving(`${r.month}|${r.run}`);
    try {
      await api.delete("/portfolio/settlement/loaded", { params: { month: r.month, run: r.run } });
      await reload();
    } catch (e) {
      setRemoveError(apiErrorMessage(e, "It could not be removed."));
    }
    setRemoving("");
  };

  const days = (c: LoadedRun["own"], total: number) => (
    <>
      {c.loaded} of {total}
      {c.loaded > 0 && c.missing.length > 0 && (
        <p className="text-xs" style={{ color: "var(--amber-light)" }}>Missing: {c.missing.join(", ")}</p>
      )}
    </>
  );

  return (
    <SettlementLayout title="Load Files" subtitle="ERCOT settlement extracts, as ERCOT sends them. Any month and any settlement run.">
      <div className="rounded-[var(--r-lg)] border p-4 space-y-3" style={cardStyle}>
        <div className="flex flex-wrap items-center gap-3">
          <input key={round} type="file" accept=".zip" multiple disabled={busy} aria-label="ERCOT ZIP files" className="text-sm"
            style={{ color: "var(--ct-text-secondary)" }}
            onChange={(e) => { setFiles(Array.from(e.target.files ?? [])); setResults([]); }} />
          <button type="button" className={primaryButton} style={primaryStyle} disabled={busy || !files.length} onClick={load}>
            {busy ? `Loading ${Math.min(results.length + 1, files.length)} of ${files.length}…` : files.length ? `Load ${files.length} file${files.length > 1 ? "s" : ""}` : "Load files"}
          </button>
        </div>
        <p className="text-xs" style={muted}>
          Choose all the ZIPs of a month together. Loading a day again replaces it. Keep this page open until it finishes.
        </p>
        {busy && <progress className="w-full" value={results.length} max={files.length} />}
        {results.length > 0 && (
          <div className="space-y-1">
            {!busy && <p className="text-sm" style={{ color: "var(--ct-text-primary)" }}>{results.length - failed} loaded{failed ? `, ${failed} not loaded` : ""}.</p>}
            <ul className="max-h-60 overflow-auto text-xs space-y-1">
              {[...results].sort((a, b) => Number(!!b.error) - Number(!!a.error)).map((r, i) => (
                <li key={i} style={{ color: r.error ? "var(--danger-light)" : "var(--ct-text-secondary)" }}>
                  {r.error && <span className="font-medium">{r.file}: </span>}{resultText(r)}
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>

      <ErrorText>{error || removeError}</ErrorText>
      {runs?.length === 0 && <p className="text-sm" style={muted}>Nothing is loaded yet.</p>}
      {runs && runs.length > 0 && (
        <div className="rounded-[var(--r-lg)] border overflow-auto" style={cardStyle}>
          <table className="w-full text-sm tabular-nums">
            <thead>
              <tr>
                {["Month", "Settlement run", "Days of our own files", "Days of market files", ""].map((h, i) => (
                  <th key={i} className="px-3 py-2 text-xs font-medium text-left" style={headStyle}>{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {runs.map((r) => (
                <tr key={`${r.month}|${r.run}`} className="border-t" style={rowStyle}>
                  <td className="px-3 py-2 whitespace-nowrap">{monthName(r.month)}</td>
                  <td className="px-3 py-2 whitespace-nowrap">{runName(r.run)}</td>
                  <td className="px-3 py-2">{days(r.own, r.days)}</td>
                  <td className="px-3 py-2">{days(r.market, r.days)}</td>
                  <td className="px-3 py-2 text-right">
                    {admin && (
                      <button type="button" className="text-xs hover:underline disabled:opacity-50" style={{ color: "var(--danger-light)" }}
                        disabled={busy || !!removing} onClick={() => remove(r)}>
                        {removing === `${r.month}|${r.run}` ? "Removing…" : "Remove"}
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </SettlementLayout>
  );
}

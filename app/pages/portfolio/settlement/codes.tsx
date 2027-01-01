import React, { useEffect, useState } from "react";
import api from "../../../utils/api";
import { apiErrorMessage } from "../../../utils/apiError";
import { cardStyle, controlClass, controlStyle } from "../../../components/PriceForecastingLayout";
import SettlementLayout, { ErrorText, headStyle, muted, rowStyle } from "../../../components/SettlementLayout";

interface Code { code: string; file_set: string; family: string; first_seen: string; last_seen: string; used: boolean }

export default function CodesPage() {
  const [search, setSearch] = useState("");
  const [data, setData] = useState<{ total: number; codes: Code[] } | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let current = true;
    const timer = setTimeout(() => {
      api
        .get("/portfolio/settlement/codes", { params: { search } })
        .then((r) => { if (current) { setData(r.data); setError(""); } })
        .catch((e) => current && setError(apiErrorMessage(e, "The codes could not be read.")));
    }, 300);
    return () => { current = false; clearTimeout(timer); };
  }, [search]);

  return (
    <SettlementLayout
      title="ERCOT Codes"
      subtitle="Every item ERCOT named in the loaded files. New ones are added when a file brings them."
      controls={
        <input type="search" aria-label="Search codes" placeholder="RTSPP_LZ or LSEGUFE_*_NORTH_*" value={search}
          onChange={(e) => setSearch(e.target.value)} className={`${controlClass} w-72`} style={controlStyle} />
      }
    >
      <ErrorText>{error}</ErrorText>
      {data && (
        <p className="text-xs" style={muted}>
          {data.total.toLocaleString("en-US")} codes{data.total > data.codes.length ? `, first ${data.codes.length} shown` : ""}
        </p>
      )}
      {data && data.codes.length > 0 && (
        <div className="rounded-[var(--r-lg)] border overflow-auto max-h-[70vh]" style={cardStyle}>
          <table className="w-full text-sm">
            <thead>
              <tr>
                {["Code", "ERCOT file", "First day", "Last day", "Used in a formula"].map((h) => (
                  <th key={h} className="sticky top-0 px-3 py-2 text-xs font-medium text-left" style={headStyle}>{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {data.codes.map((c) => (
                <tr key={`${c.file_set}${c.family}${c.code}`} className="border-t" style={rowStyle}>
                  <td className="px-3 py-1.5 font-mono text-xs">{c.code}</td>
                  <td className="px-3 py-1.5 whitespace-nowrap" style={muted}>{c.family} · {c.file_set === "CODE" ? "our own" : "market"}</td>
                  <td className="px-3 py-1.5 whitespace-nowrap">{c.first_seen}</td>
                  <td className="px-3 py-1.5 whitespace-nowrap">{c.last_seen}</td>
                  <td className="px-3 py-1.5">{c.used ? "Yes" : ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </SettlementLayout>
  );
}

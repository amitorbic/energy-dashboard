import React, { useCallback, useEffect, useState } from "react";
import api from "../../../utils/api";
import { apiErrorMessage } from "../../../utils/apiError";
import { cardStyle, controlClass, controlStyle } from "../../../components/PriceForecastingLayout";
import SettlementLayout, {
  ErrorText, headStyle, muted, primaryButton, primaryStyle, rowStyle, useIsAdmin,
} from "../../../components/SettlementLayout";

interface Formula {
  id?: number; name: string; description: string | null; unit: string; formula: string;
  month_total: "sum" | "average"; effective_from: string; effective_to: string | null; sort_order: number;
}
const BLANK: Formula = {
  name: "", description: "", unit: "$/MWh", formula: "", month_total: "average",
  effective_from: "2000-01-01", effective_to: null, sort_order: 100,
};

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return <label className="flex flex-col gap-1 text-xs" style={{ color: "var(--ct-text-secondary)" }}>{label}{children}</label>;
}

export default function FormulasPage() {
  const admin = useIsAdmin();
  const [rows, setRows] = useState<Formula[] | null>(null);
  const [edit, setEdit] = useState<Formula | null>(null);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);

  const reload = useCallback(
    () => api.get<Formula[]>("/portfolio/settlement/formulas").then((r) => setRows(r.data))
      .catch((e) => setError(apiErrorMessage(e, "The formulas could not be read."))), []);
  useEffect(() => { reload(); }, [reload]);

  const start = (f: Formula) => { setEdit(f); setError(""); setNote(""); window.scrollTo({ top: 0 }); };
  const set = (change: Partial<Formula>) => setEdit((e) => e && { ...e, ...change });

  const run = async (work: () => Promise<string>) => {
    setBusy(true);
    setError("");
    try {
      setNote(await work());
      setEdit(null);
      await reload();
    } catch (e) {
      setError(apiErrorMessage(e, "It could not be saved."));
    }
    setBusy(false);
  };

  const save = (e: React.FormEvent) => {
    e.preventDefault();
    if (!edit) return;
    const { id, ...body } = edit;
    run(async () => {
      const url = "/portfolio/settlement/formulas";
      const r = await (id ? api.put(`${url}/${id}`, body) : api.post(url, body));
      const unseen: string[] = r.data.codes_not_seen;
      return `${r.data.saved} saved.${unseen.length ? ` Not in any loaded file yet: ${unseen.join(", ")}` : ""}`;
    });
  };

  const remove = () => {
    if (!edit?.id || !window.confirm(`Delete the formula ${edit.name}?`)) return;
    run(async () => `${(await api.delete(`/portfolio/settlement/formulas/${edit.id}`)).data.deleted} deleted.`);
  };

  const input = { className: controlClass, style: controlStyle };
  return (
    <SettlementLayout
      title="Formulas"
      subtitle="How each charge is worked out, for every 15 minutes of the day."
      controls={admin && !edit && (
        <button type="button" className={primaryButton} style={primaryStyle} onClick={() => start(BLANK)}>Add formula</button>
      )}
    >
      <ErrorText>{error}</ErrorText>
      {note && <p className="text-sm" style={{ color: "var(--ct-text-primary)" }}>{note}</p>}

      {edit && (
        <form onSubmit={save} className="rounded-[var(--r-lg)] border p-4 space-y-3" style={cardStyle}>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            <Field label="Name"><input required maxLength={100} value={edit.name} onChange={(e) => set({ name: e.target.value })} {...input} /></Field>
            <Field label="Unit">
              <select value={edit.unit} onChange={(e) => set({ unit: e.target.value })} {...input}>
                {["$/MWh", "$", "MWh", "MW"].map((u) => <option key={u}>{u}</option>)}
              </select>
            </Field>
            <Field label="Month figure">
              <select value={edit.month_total} onChange={(e) => set({ month_total: e.target.value as Formula["month_total"] })} {...input}>
                <option value="average">Average of the intervals</option>
                <option value="sum">Total of the intervals</option>
              </select>
            </Field>
            <Field label="From"><input type="date" required value={edit.effective_from} onChange={(e) => set({ effective_from: e.target.value })} {...input} /></Field>
            <Field label="To (blank if still in use)"><input type="date" value={edit.effective_to ?? ""} onChange={(e) => set({ effective_to: e.target.value || null })} {...input} /></Field>
            <Field label="Place in the list"><input type="number" required value={edit.sort_order} onChange={(e) => set({ sort_order: Number(e.target.value) })} {...input} /></Field>
          </div>
          <Field label="Formula">
            <textarea required rows={3} maxLength={4000} value={edit.formula} onChange={(e) => set({ formula: e.target.value })}
              className={`${controlClass} font-mono`} style={controlStyle} />
          </Field>
          <p className="text-xs" style={muted}>
            [CODE] is an ERCOT item, and * in it adds up every match. {"{Name}"} is another formula.
            Use + - * / ( ), comparisons, MIN, MAX, ABS and IF(test, yes, no). OPT([CODE]) counts as zero on days ERCOT did not send it.
            Hourly items have the same value in their four quarters, so divide an hourly dollar or MWh amount by 4.
          </p>
          <Field label="Note"><input maxLength={500} value={edit.description ?? ""} onChange={(e) => set({ description: e.target.value })} {...input} /></Field>
          <div className="flex gap-3">
            <button type="submit" disabled={busy} className={primaryButton} style={primaryStyle}>{busy ? "Saving…" : "Save"}</button>
            <button type="button" disabled={busy} className={`${primaryButton} border`} style={controlStyle} onClick={() => setEdit(null)}>Cancel</button>
            {edit.id && <button type="button" disabled={busy} className="ml-auto text-sm hover:underline" style={{ color: "var(--danger-light)" }} onClick={remove}>Delete</button>}
          </div>
        </form>
      )}

      {rows && (
        <div className="rounded-[var(--r-lg)] border overflow-auto" style={cardStyle}>
          <table className="w-full text-sm">
            <thead>
              <tr>
                {["Charge", "Formula", "Unit", "In use", ""].map((h, i) => (
                  <th key={i} className="px-3 py-2 text-xs font-medium text-left" style={headStyle}>{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((f) => (
                <tr key={f.id} className="border-t align-top" style={rowStyle}>
                  <td className="px-3 py-2">{f.name}<p className="text-xs" style={muted}>{f.description}</p></td>
                  <td className="px-3 py-2 font-mono text-xs break-words min-w-64">{f.formula}</td>
                  <td className="px-3 py-2 whitespace-nowrap" style={muted}>{f.unit}</td>
                  <td className="px-3 py-2 whitespace-nowrap text-xs" style={muted}>
                    {f.effective_from <= "2000-01-01" && !f.effective_to ? "Always" : `${f.effective_from} to ${f.effective_to ?? "now"}`}
                  </td>
                  <td className="px-3 py-2">
                    {admin && <button type="button" className="text-xs hover:underline" style={{ color: "var(--accent-light)" }} onClick={() => start(f)}>Change</button>}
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

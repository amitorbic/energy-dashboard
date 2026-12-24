import { useCallback, useEffect, useMemo, useState } from "react";
import BillingEngineLayout from "../../components/BillingEngineLayout";
import api from "../../utils/api";

// Posted bills going out by the bill mode on the customer's home:
// email, print or printemail (blank = email). Print gives a ZIP of single
// PDFs; printed bills are then marked mailed. A bill becomes "sent" once
// every part of its mode is done.

type Step = "print" | "mail" | "email";

interface Row {
  id: number;
  invoice_number: string;
  account_number: string | null;
  esi_id: string;
  amount_due: number | null;
  due_date: string | null;
  mode: string | null;
  mode_error: string | null;
  todo: string[];
  print_batch: string | null;
  printed_at: string | null;
  emailed_to: string | null;
  delivery_error: string | null;
}

interface Result { id: number; success: boolean; reason?: string }

const TABS: { key: Step; label: string; action: string }[] = [
  { key: "print", label: "To print", action: "Print selected (ZIP)" },
  { key: "mail",  label: "To mail",  action: "Mark selected mailed" },
  { key: "email", label: "To email", action: "Email selected" },
];

const MODE_LABEL: Record<string, string> = { email: "Email", print: "Print", printemail: "Print + Email" };

export default function BillDeliveryPage() {
  const [step, setStep]       = useState<Step>("print");
  const [rows, setRows]       = useState<Row[]>([]);
  const [problems, setProblems] = useState<Row[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError]     = useState("");
  const [picked, setPicked]   = useState<Set<number>>(new Set());
  const [busy, setBusy]       = useState(false);
  const [msg, setMsg]         = useState("");
  const [skips, setSkips]     = useState<Result[]>([]);

  const load = useCallback(async (s: Step) => {
    setLoading(true); setError(""); setPicked(new Set());
    try {
      const res = await api.get(`/billing-engine/delivery/queue?step=${s}`);
      const all = res.data as Row[];
      setRows(all.filter((r) => !r.mode_error));
      setProblems(all.filter((r) => r.mode_error));
    } catch (e: any) {
      setError(e?.response?.data?.detail ?? "Failed to load bills.");
      setRows([]); setProblems([]);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(step); }, [load, step]);

  const allPicked = rows.length > 0 && picked.size === rows.length;
  const toggleAll = () => setPicked(allPicked ? new Set() : new Set(rows.map((r) => r.id)));
  const toggle = (id: number) => setPicked((p) => {
    const n = new Set(p);
    n.has(id) ? n.delete(id) : n.add(id);
    return n;
  });

  const total = useMemo(
    () => rows.filter((r) => picked.has(r.id)).reduce((s, r) => s + (r.amount_due ?? 0), 0),
    [rows, picked],
  );

  const run = async () => {
    const ids = Array.from(picked);
    if (!ids.length) return;
    setBusy(true); setMsg(""); setSkips([]);
    try {
      if (step === "print") {
        const res = await api.post("/billing-engine/delivery/print", { invoice_ids: ids }, { responseType: "blob" });
        const info = JSON.parse(res.headers["x-print-result"] ?? "{}");
        const url = URL.createObjectURL(res.data);
        const a = document.createElement("a");
        a.href = url; a.download = `${info.batch ?? "print"}.zip`; a.click();
        URL.revokeObjectURL(url);
        setMsg(`Batch ${info.batch}: ${info.succeeded} printed, ${info.skipped} skipped.`);
      } else {
        const path = step === "mail" ? "mailed" : "email";
        const res = await api.post(`/billing-engine/delivery/${path}`, { invoice_ids: ids });
        setMsg(`${res.data.succeeded} ${step === "mail" ? "marked mailed" : "emailed"}, ${res.data.skipped} skipped.`);
        setSkips((res.data.results as Result[]).filter((r) => !r.success));
      }
      await load(step);
    } catch (e: any) {
      let detail = e?.response?.data?.detail;
      if (e?.response?.data instanceof Blob) {
        try { detail = JSON.parse(await e.response.data.text()).detail; } catch { /* keep */ }
      }
      if (detail && typeof detail === "object") {
        setMsg(`Nothing printed: ${detail.skipped} skipped.`);
        setSkips((detail.results as Result[]).filter((r) => !r.success));
      } else {
        setMsg(detail ?? "Action failed.");
      }
    } finally {
      setBusy(false);
    }
  };

  const openPdf = async (id: number) => {
    try {
      const res = await api.get(`/billing-engine/invoices/${id}/pdf`, { responseType: "blob" });
      window.open(URL.createObjectURL(res.data), "_blank");
    } catch {
      setMsg("Could not open the bill PDF.");
    }
  };

  const tab = TABS.find((t) => t.key === step)!;

  return (
    <BillingEngineLayout title="Bill Delivery">
      <div className="mb-5">
        <h2 className="text-base font-semibold text-gray-800">Bill Delivery</h2>
        <p className="text-xs text-gray-500 mt-1">
          Posted bills go out by the bill mode on the customer&apos;s home: Email, Print, or Print + Email (blank = Email).
          A bill is marked sent when every part is done.
        </p>
      </div>

      <div className="flex gap-1 mb-4 border-b border-gray-200">
        {TABS.map((t) => (
          <button key={t.key} onClick={() => { setStep(t.key); setMsg(""); setSkips([]); }}
            className={`px-4 py-2 text-sm -mb-px border-b-2 ${step === t.key ? "border-blue-600 text-blue-700 font-medium" : "border-transparent text-gray-500 hover:text-gray-700"}`}>
            {t.label}
          </button>
        ))}
      </div>

      <div className="flex items-center gap-3 mb-3">
        <button onClick={run} disabled={busy || picked.size === 0}
          className="px-3 py-1.5 text-sm rounded bg-blue-600 text-white disabled:opacity-40">
          {busy ? "Working…" : tab.action}
        </button>
        <span className="text-xs text-gray-500">
          {picked.size} of {rows.length} selected{picked.size ? ` · $${total.toFixed(2)}` : ""}
        </span>
        <button onClick={() => load(step)} className="ml-auto text-xs text-gray-500 hover:text-gray-700">Refresh</button>
      </div>

      {msg && <div className="mb-3 text-sm text-gray-700 bg-gray-50 border border-gray-200 rounded px-3 py-2">{msg}</div>}
      {skips.length > 0 && (
        <ul className="mb-3 text-xs text-red-700 bg-red-50 border border-red-200 rounded px-3 py-2 space-y-0.5">
          {skips.map((s) => <li key={s.id}>Bill #{s.id}: {s.reason}</li>)}
        </ul>
      )}
      {error && <div className="mb-3 text-sm text-red-700">{error}</div>}

      <div className="overflow-x-auto border border-gray-200 rounded">
        <table className="min-w-full text-sm">
          <thead className="bg-gray-50 text-xs text-gray-500 uppercase">
            <tr>
              <th className="px-3 py-2 text-left"><input type="checkbox" checked={allPicked} onChange={toggleAll} /></th>
              <th className="px-3 py-2 text-left">Bill</th>
              <th className="px-3 py-2 text-left">Customer ID</th>
              <th className="px-3 py-2 text-left">ESI ID</th>
              <th className="px-3 py-2 text-right">Amount due</th>
              <th className="px-3 py-2 text-left">Due</th>
              <th className="px-3 py-2 text-left">Bill mode</th>
              <th className="px-3 py-2 text-left">Still to do</th>
              {step === "mail" && <th className="px-3 py-2 text-left">Print batch</th>}
              <th className="px-3 py-2 text-left">Last problem</th>
            </tr>
          </thead>
          <tbody>
            {loading ? (
              <tr><td colSpan={10} className="px-3 py-6 text-center text-gray-400">Loading…</td></tr>
            ) : rows.length === 0 ? (
              <tr><td colSpan={10} className="px-3 py-6 text-center text-gray-400">Nothing to {step}.</td></tr>
            ) : rows.map((r) => (
              <tr key={r.id} className="border-t border-gray-100">
                <td className="px-3 py-1.5"><input type="checkbox" checked={picked.has(r.id)} onChange={() => toggle(r.id)} /></td>
                <td className="px-3 py-1.5">
                  <button className="text-blue-600 hover:underline" onClick={() => openPdf(r.id)}>
                    {r.invoice_number}
                  </button>
                </td>
                <td className="px-3 py-1.5">{r.account_number ?? "—"}</td>
                <td className="px-3 py-1.5 font-mono text-xs">{r.esi_id}</td>
                <td className="px-3 py-1.5 text-right">{r.amount_due != null ? r.amount_due.toFixed(2) : "—"}</td>
                <td className="px-3 py-1.5">{r.due_date ?? "—"}</td>
                <td className="px-3 py-1.5">{r.mode ? MODE_LABEL[r.mode] : "—"}</td>
                <td className="px-3 py-1.5">{r.todo.join(", ")}</td>
                {step === "mail" && <td className="px-3 py-1.5 text-xs">{r.print_batch ?? "—"}</td>}
                <td className="px-3 py-1.5 text-xs text-red-700">{r.delivery_error ?? ""}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {problems.length > 0 && (
        <div className="mt-6">
          <h3 className="text-sm font-semibold text-red-700 mb-2">Can&apos;t go out: bill mode not readable ({problems.length})</h3>
          <div className="overflow-x-auto border border-red-200 rounded">
            <table className="min-w-full text-sm">
              <thead className="bg-red-50 text-xs text-red-700 uppercase">
                <tr>
                  <th className="px-3 py-2 text-left">Bill</th>
                  <th className="px-3 py-2 text-left">Customer ID</th>
                  <th className="px-3 py-2 text-left">ESI ID</th>
                  <th className="px-3 py-2 text-left">Why</th>
                </tr>
              </thead>
              <tbody>
                {problems.map((r) => (
                  <tr key={r.id} className="border-t border-red-100">
                    <td className="px-3 py-1.5">{r.invoice_number}</td>
                    <td className="px-3 py-1.5">{r.account_number ?? "—"}</td>
                    <td className="px-3 py-1.5 font-mono text-xs">{r.esi_id}</td>
                    <td className="px-3 py-1.5 text-xs">{r.mode_error}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </BillingEngineLayout>
  );
}

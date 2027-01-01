// The payment agent's day: what waits at each step. It changes nothing by itself.
import Link from "next/link";
import { useEffect, useState } from "react";
import Layout from "../../../components/Layout";
import { AgentTabs, Notice, PaymentTabs, errorText, muted } from "../../../components/PaymentParts";
import api from "../../../utils/api";

interface Batch { key: string; step: string; label: string; count: number; link: string; kind: "DO" | "FIX" | "WAIT"; why: string | null }

export default function PaymentAgentPage() {
  const [data, setData] = useState<{ batches: Batch[]; steps: { key: string; label: string }[] } | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    api.get("/payments/agent/today").then(({ data }) => setData(data)).catch((e) => setError(errorText(e)));
  }, []);
  return (
    <Layout title="Payments">
      <PaymentTabs />
      <AgentTabs />
      {error && <Notice kind="bad">{error}</Notice>}
      {!data && !error && <p className="text-sm" style={muted}>Looking at today&apos;s work...</p>}
      {data?.steps.map((s) => {
        const list = data.batches.filter((b) => b.step === s.key);
        return (
          <section key={s.key} className="mb-5">
            <h2 className="text-sm font-semibold mb-2" style={{ color: "var(--ct-text-primary)" }}>{s.label}</h2>
            {list.length === 0 ? <p className="text-sm" style={muted}>Nothing waiting.</p> : (
              <ul className="rounded-[var(--r-lg)] border text-sm" style={{ background: "var(--ct-surface)", borderColor: "var(--ct-border-default)" }}>
                {list.map((b, i) => (
                  <li key={b.key} className={`flex items-start gap-4 px-4 py-2.5 ${i ? "border-t" : ""}`} style={{ borderColor: "var(--ct-border-subtle)" }}>
                    <span className="w-14 text-right font-semibold tabular-nums"
                      style={{ color: b.kind === "FIX" ? "var(--danger-light)" : "var(--ct-text-primary)" }}>{b.count.toLocaleString()}</span>
                    <span style={{ color: "var(--ct-text-secondary)" }}>{b.label}{b.why && <span className="block text-xs" style={muted}>{b.why}</span>}</span>
                    <Link href={b.link} aria-label={`Open: ${b.label}`} className="ml-auto hover:underline" style={{ color: "var(--accent-light)" }}>Open</Link>
                  </li>
                ))}
              </ul>
            )}
          </section>
        );
      })}
    </Layout>
  );
}

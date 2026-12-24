import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import BillingEngineLayout from "../../components/BillingEngineLayout";
import api from "../../utils/api";
import { apiErrorMessage } from "../../utils/apiError";
import { ErrorBox, Loading, Panel } from "../../components/ReportBits";

// The billing agent's Today page: what waits at each billing step, in batches.
// It only reads. Each batch is handled by a person on the screen it links to.

interface Batch {
  key: string;
  step: string;
  label: string;
  count: number;
  more: boolean;
  link: string;
  kind: "DO" | "FIX" | "WAIT";
  why: string | null;
}
interface Today {
  batches: Batch[];
  steps: { key: string; label: string }[];
}

const KIND: Record<Batch["kind"], { text: string; color: string }> = {
  DO: { text: "Ready for a person", color: "var(--ct-text-primary)" },
  FIX: { text: "Needs looking at", color: "var(--amber-light)" },
  WAIT: { text: "Waiting", color: "var(--ct-text-muted)" },
};

export default function BillingAgentToday() {
  const [data, setData] = useState<Today | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    setError(null);
    api
      .get<Today>("/billing-engine/agent/today")
      .then((r) => setData(r.data))
      .catch((e) => setError(apiErrorMessage(e, "Failed to load today's billing work")));
  }, []);
  useEffect(() => {
    load();
  }, [load]);

  return (
    <BillingEngineLayout title="Billing agent">
      <div className="flex flex-wrap items-center gap-3 mb-4 text-xs">
        <h1 className="text-lg font-semibold mr-auto" style={{ color: "var(--ct-text-primary)" }}>Billing agent: today</h1>
        <Link href="/billing/agent/calls" className="hover:underline">Calls</Link>
        <Link href="/billing/agent/rules" className="hover:underline">Rules</Link>
        <button onClick={load} className="px-2 py-0.5 rounded-[var(--r-md)] border" style={{ borderColor: "var(--ct-border-default)" }}>
          Refresh
        </button>
      </div>
      {error && <ErrorBox msg={error} />}
      {!data && !error && <Loading />}
      {data && (
        <div className="space-y-4">
          {data.steps.map((s) => {
            const rows = data.batches.filter((b) => b.step === s.key);
            return (
              <Panel key={s.key} title={s.label} note={rows.length ? undefined : "Nothing waiting."}>
                {rows.length > 0 && (
                  <ul className="divide-y text-xs" style={{ borderColor: "var(--ct-border-default)" }}>
                    {rows.map((b) => (
                      <li key={b.key} className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5 py-1.5">
                        <span className="w-16 text-right font-semibold tabular-nums" style={{ color: "var(--ct-text-primary)" }}>
                          {b.count.toLocaleString()}{b.more ? "+" : ""}
                        </span>
                        <span className="flex-1 min-w-[14rem]" style={{ color: "var(--ct-text-primary)" }}>
                          {b.label}
                          {b.why && <span className="block" style={{ color: "var(--ct-text-muted)" }}>{b.why}</span>}
                        </span>
                        <span style={{ color: KIND[b.kind].color }}>{KIND[b.kind].text}</span>
                        <Link href={b.link} className="hover:underline whitespace-nowrap">Open</Link>
                      </li>
                    ))}
                  </ul>
                )}
              </Panel>
            );
          })}
          <p className="text-xs" style={{ color: "var(--ct-text-muted)" }}>
            The agent only counts. Generating, posting, reverting and sending bills stay with a person on those screens.
            Counts use the Review screen&apos;s default range (867s received in the last 12 months).
          </p>
        </div>
      )}
    </BillingEngineLayout>
  );
}

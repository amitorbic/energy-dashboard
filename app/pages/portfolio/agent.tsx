import React, { useEffect, useRef, useState } from "react";
import Link from "next/link";
import Layout from "../../components/Layout";
import { cardStyle, controlClass, controlStyle } from "../../components/PriceForecastingLayout";
import { ErrorText, muted, primaryButton, primaryStyle } from "../../components/SettlementLayout";
import api from "../../utils/api";
import { apiErrorMessage } from "../../utils/apiError";

interface Option { label: string; question: string }
interface Answer { id: number; kind: "ANSWER" | "ASK" | "NOT_HELD" | "MISSING"; text: string; options: Option[]; source: string | null; link: string | null }
interface Turn { shown: string; answer?: Answer; error?: string }

const EXAMPLES = ["What were energy losses in July?", "What was our average buying rate?", "Excess and deficiency for July 2021"];
const SCREENS: Record<string, string> = {
  "/portfolio/settlement": "Open Charges",
  "/portfolio/settlement/invoice": "Open Resettlement",
  "/portfolio/settlement/files": "Open Load Files",
  "/portfolio/mtm": "Open MTM",
};

export default function PortfolioAgentPage() {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [question, setQuestion] = useState("");
  const [busy, setBusy] = useState(false);
  const end = useRef<HTMLDivElement>(null);

  useEffect(() => { end.current?.scrollIntoView({ block: "nearest" }); }, [turns]);

  const ask = async (words: string, shown = words) => {
    if (busy || !words.trim()) return;
    const after = [...turns].reverse().find((t) => t.answer)?.answer?.id ?? null;
    const finish = (result: Partial<Turn>) => setTurns((all) => [...all.slice(0, -1), { shown, ...result }]);
    setBusy(true);
    setQuestion("");
    setTurns((all) => [...all, { shown }]);
    try {
      finish({ answer: (await api.post<Answer>("/portfolio/agent/ask", { question: words, after_id: after })).data });
    } catch (e) {
      finish({ error: apiErrorMessage(e, "The question could not be answered. Please try again.") });
    } finally {
      setBusy(false);
    }
  };

  const chip = (o: Option) => (
    <button key={o.label} type="button" disabled={busy} onClick={() => ask(o.question, o.label)}
      className={`${controlClass} disabled:opacity-50`} style={controlStyle}>{o.label}</button>
  );

  return (
    <Layout title="Portfolio Agent">
      <div className="max-w-3xl space-y-6">
        <div>
          <h1 className="text-xl font-bold" style={{ color: "var(--ct-text-primary)" }}>Portfolio Agent</h1>
          <p className="text-xs mt-0.5" style={muted}>Ask about a settlement month. Every number comes from Shadow Settlement.</p>
        </div>

        {turns.length === 0 && (
          <div className="flex flex-wrap gap-2">{EXAMPLES.map((q) => chip({ label: q, question: q }))}</div>
        )}

        <div className="space-y-5" aria-live="polite">
          {turns.map((t, i) => (
            <div key={i} className="space-y-2">
              <p className="text-sm font-medium" style={{ color: "var(--ct-text-secondary)" }}>{t.shown}</p>
              <div className="rounded-[var(--r-lg)] border p-4 space-y-2" style={cardStyle}>
                {!t.answer && !t.error && <p className="text-sm" style={muted}>Working it out. A month takes about 15 seconds…</p>}
                <ErrorText>{t.error}</ErrorText>
                {t.answer && (
                  <p className="text-sm whitespace-pre-line tabular-nums" style={{ color: "var(--ct-text-primary)" }}>{t.answer.text}</p>
                )}
                {t.answer && t.answer.options.length > 0 && i === turns.length - 1 && (
                  <div className="flex flex-wrap gap-2">{t.answer.options.map(chip)}</div>
                )}
                {t.answer && (t.answer.source || t.answer.link) && (
                  <p className="text-xs" style={muted}>
                    {t.answer.source}{t.answer.source && t.answer.link && " · "}
                    {t.answer.link && <Link href={t.answer.link} className="underline">{SCREENS[t.answer.link] ?? "Open the screen"}</Link>}
                  </p>
                )}
              </div>
            </div>
          ))}
          <div ref={end} />
        </div>

        <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); ask(question); }}>
          <input aria-label="Your question" value={question} onChange={(e) => setQuestion(e.target.value)} maxLength={500}
            placeholder="What were losses in July?" className={`${controlClass} flex-1 min-w-0`} style={controlStyle} />
          <button type="submit" disabled={busy || !question.trim()} className={primaryButton} style={primaryStyle}>Ask</button>
        </form>
      </div>
    </Layout>
  );
}

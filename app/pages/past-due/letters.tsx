import { useCallback, useEffect, useState } from "react";
import PastDueLayout from "../../components/PastDueLayout";
import api from "../../utils/api";
import { apiErrorMessage } from "../../utils/apiError";
import { ErrorBox, Loading, Panel } from "../../components/ReportBits";
import { Badge, LettersInfo, TemplateInfo, btnStyle } from "../../components/LetterBits";

// The agent's letter templates: wording, merge fields, where each came from,
// and whether it is reviewed by a person or released automatically.

const GROUPS: { title: string; pick: (t: TemplateInfo) => boolean }[] = [
  { title: "Playbook letters", pick: (t) => !t.situation && t.channel !== "CALL" && t.steps.length > 0 },
  { title: "Situation letters (any stage)", pick: (t) => t.situation && t.channel !== "CALL" },
  { title: "Attachments", pick: (t) => !t.situation && t.channel !== "CALL" && t.steps.length === 0 },
  { title: "Call scripts", pick: (t) => t.channel === "CALL" },
];

function TemplateCard({ t, isManager, onMode }: { t: TemplateInfo; isManager: boolean; onMode: (key: string, mode: string) => void }) {
  const [show, setShow] = useState(false);
  return (
    <div className="border-b py-3 text-xs" style={{ borderColor: "var(--ct-border-default)" }}>
      <div className="flex flex-wrap items-center gap-2">
        <b style={{ color: "var(--ct-text-primary)" }}>{t.name}</b>
        <Badge text={t.source === "LEGACY" ? "Company wording" : "Placeholder wording"} tone={t.source === "LEGACY" ? undefined : "var(--amber-light)"} />
        {t.manager && <Badge text="Manager approves" tone="var(--amber-light)" />}
        {t.via_dnp_review && <Badge text="Issued when DNP review is approved" />}
        <span style={{ color: "var(--ct-text-muted)" }}>
          {t.channel === "CALL" ? "Call" : t.channel === "LETTER" ? "Letter" : "Email"} to {t.audience === "BROKER" ? "broker" : "customer"}
          {t.steps.length ? ` · steps ${t.steps.join(", ")}` : ""}
          {t.attachment ? ` · sent with ${t.attachment}` : ""}
        </span>
        <span className="ml-auto flex items-center gap-1">
          {t.channel !== "CALL" &&
            (t.can_auto ? (
              (["REVIEW", "AUTO"] as const).map((m) => (
                <button
                  key={m}
                  disabled={!isManager}
                  onClick={() => t.mode !== m && onMode(t.key, m)}
                  title={isManager ? "" : "Only a manager can change this"}
                  className="px-2 py-0.5 rounded-[var(--r-md)] border disabled:cursor-not-allowed"
                  style={t.mode === m ? { background: "var(--ct-text-primary)", color: "var(--ct-surface)", borderColor: "var(--ct-text-primary)" } : btnStyle}
                >
                  {m === "REVIEW" ? "Review first" : "Auto"}
                </button>
              ))
            ) : (
              <span style={{ color: "var(--ct-text-muted)" }}>Always reviewed</span>
            ))}
          <button onClick={() => setShow((s) => !s)} className="px-2 py-0.5 rounded-[var(--r-md)] border" style={btnStyle}>
            {show ? "Hide" : "Wording"}
          </button>
        </span>
      </div>
      {t.note && <p className="mt-1" style={{ color: "var(--ct-text-muted)" }}>{t.note}</p>}
      {show && (
        <div className="mt-2 rounded-[var(--r-md)] border p-2" style={{ borderColor: "var(--ct-border-default)" }}>
          {t.subject && <p className="font-medium mb-1" style={{ color: "var(--ct-text-primary)" }}>{t.subject}</p>}
          <pre className="whitespace-pre-wrap font-mono leading-relaxed" style={{ color: "var(--ct-text-secondary)" }}>{t.body}</pre>
          <p className="mt-2" style={{ color: "var(--ct-text-muted)" }}>Fields: {t.fields.map((f) => `{${f}}`).join(" ")}</p>
        </div>
      )}
    </div>
  );
}

export default function LettersPage() {
  const [data, setData] = useState<LettersInfo | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(
    () =>
      api
        .get("/collections/agent/letters")
        .then((r) => setData(r.data))
        .catch((e) => setError(apiErrorMessage(e, "Failed to load the letters"))),
    [],
  );
  useEffect(() => {
    load();
  }, [load]);

  const setMode = async (key: string, mode: string) => {
    setError(null);
    try {
      await api.put(`/collections/agent/letters/${key}/mode`, { mode });
      await load();
    } catch (e) {
      setError(apiErrorMessage(e, "Could not change the send mode"));
    }
  };

  return (
    <PastDueLayout title="Letters">
      {error && <ErrorBox msg={error} />}
      {!data && !error && <Loading />}
      {data && (
        <>
          <div className="mb-4 rounded-[var(--r-lg)] border px-4 py-3 text-xs space-y-1" style={{ borderColor: "var(--ct-border-default)", color: "var(--ct-text-secondary)" }}>
            <p>
              <b>Templates version {data.version}.</b> “Auto” letters skip review only when every compliance check passes; placeholder
              wording, manager letters and call scripts are always reviewed. Nothing is emailed from this app yet.
            </p>
            {data.company_missing.length > 0 && (
              <p style={{ color: "var(--amber-light)" }}>
                Company details not set ({data.company_missing.join(", ")}): letters that use them are blocked until they are set on
                the server (COLLECTIONS_COMPANY_* settings).
              </p>
            )}
          </div>
          {GROUPS.map((g, i) => {
            const list = data.templates.filter(g.pick);
            if (!list.length) return null;
            return (
              <Panel key={g.title} title={g.title} tour={i === 0 ? "letters" : undefined}>
                {list.map((t) => (
                  <TemplateCard key={t.key} t={t} isManager={data.is_manager} onMode={setMode} />
                ))}
              </Panel>
            );
          })}
        </>
      )}
    </PastDueLayout>
  );
}

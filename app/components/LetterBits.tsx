import { useEffect, useState } from "react";
import api from "../utils/api";
import { apiErrorMessage } from "../utils/apiError";

// Shared pieces for the agent's letters (step 2): compliance checks and the
// draft editor. Nothing is emailed: "Release" only files the letter in the
// local outbox and records it on the account.

export interface CheckItem {
  level: "BLOCK" | "WARN";
  message: string;
}
export interface OutboxItem {
  id: number;
  account_id: number;
  customer_name: string;
  account_number: string;
  track: string;
  total_due: number;
  template_key: string;
  template_name: string;
  source: string | null;
  step_key: string | null;
  channel: string;
  audience: string;
  to_address: string | null;
  subject: string;
  body: string;
  status: "NEEDS_REVIEW" | "SENT_LOCAL" | "DISCARDED";
  needs_manager: boolean;
  checks: CheckItem[];
  blocked: boolean;
  edited: boolean;
  created_by: string;
  created_at: string;
  reviewed_by: string | null;
  reviewed_at: string | null;
  sent_at: string | null;
}
export interface TemplateInfo {
  key: string;
  name: string;
  channel: "EMAIL" | "LETTER" | "CALL";
  audience: "CUSTOMER" | "BROKER";
  source: "LEGACY" | "PLACEHOLDER";
  steps: string[];
  situation: boolean;
  manager: boolean;
  via_dnp_review: boolean;
  attachment: string | null;
  note: string;
  fields: string[];
  subject: string;
  body: string;
  mode: "REVIEW" | "AUTO";
  can_auto: boolean;
}
export interface LettersInfo {
  version: string;
  templates: TemplateInfo[];
  company_missing: string[];
  is_manager: boolean;
}

export const btnStyle = { borderColor: "var(--ct-border-default)", color: "var(--ct-text-secondary)" };
export const primaryStyle = { background: "var(--ct-text-primary)", color: "var(--ct-surface)" };
export const fieldStyle = {
  borderColor: "var(--ct-border-default)",
  background: "var(--ct-surface)",
  color: "var(--ct-text-primary)",
};

export function Badge({ text, tone }: { text: string; tone?: string }) {
  return (
    <span
      className="px-1.5 py-0.5 rounded border text-[10px] font-semibold whitespace-nowrap"
      style={{ borderColor: tone ?? "var(--ct-border-default)", color: tone ?? "var(--ct-text-secondary)" }}
    >
      {text}
    </span>
  );
}

export const STATUS_TEXT: Record<OutboxItem["status"], string> = {
  NEEDS_REVIEW: "Needs review",
  SENT_LOCAL: "In outbox (not emailed)",
  DISCARDED: "Discarded",
};

export function Checks({ checks }: { checks: CheckItem[] }) {
  if (!checks.length)
    return <p className="text-xs" style={{ color: "var(--ct-text-muted)" }}>✓ All checks pass.</p>;
  return (
    <ul className="text-xs space-y-0.5">
      {checks.map((c) => (
        <li key={c.message} style={{ color: c.level === "BLOCK" ? "var(--danger-light)" : "var(--amber-light)" }}>
          {c.level === "BLOCK" ? "✕ Must fix: " : "! Check: "}
          {c.message}
        </li>
      ))}
    </ul>
  );
}

/** Review one outbox item: edit (while it needs review), release or discard. */
export function DraftEditor({
  id,
  isManager,
  onChanged,
}: {
  id: number;
  isManager: boolean;
  onChanged?: (item: OutboxItem) => void;
}) {
  const [item, setItem] = useState<OutboxItem | null>(null);
  const [subject, setSubject] = useState("");
  const [body, setBody] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [reason, setReason] = useState("");

  const take = (it: OutboxItem) => {
    setItem(it);
    setSubject(it.subject);
    setBody(it.body);
  };

  useEffect(() => {
    api
      .get(`/collections/agent/outbox/${id}`)
      .then((r) => take(r.data))
      .catch((e) => setErr(apiErrorMessage(e, "Could not load the letter")));
  }, [id]);

  if (!item) return err ? <p className="text-xs" style={{ color: "var(--danger-light)" }}>{err}</p> : null;

  const open = item.status === "NEEDS_REVIEW";
  const dirty = subject !== item.subject || body !== item.body;
  const managerBlock = item.needs_manager && !isManager;

  const act = async (fn: () => Promise<{ data: OutboxItem }>, fail: string) => {
    setBusy(true);
    setErr(null);
    try {
      const r = await fn();
      take(r.data);
      onChanged?.(r.data);
    } catch (e) {
      setErr(apiErrorMessage(e, fail));
      // the server may have refreshed the checks
      api.get(`/collections/agent/outbox/${id}`).then((r) => setItem(r.data)).catch(() => {});
    } finally {
      setBusy(false);
    }
  };

  const save = () => act(() => api.patch(`/collections/agent/outbox/${id}`, { subject, body }), "Could not save");
  const release = () => act(() => api.post(`/collections/agent/outbox/${id}/release`), "Could not release");
  const discard = () =>
    act(() => api.post(`/collections/agent/outbox/${id}/discard`, { reason: reason.trim() || null }), "Could not discard");

  return (
    <div className="rounded-[var(--r-lg)] border p-3 space-y-2 text-xs" style={{ borderColor: "var(--ct-border-default)" }}>
      <div className="flex flex-wrap items-center gap-2">
        <b style={{ color: "var(--ct-text-primary)" }}>{item.template_name}</b>
        <Badge text={STATUS_TEXT[item.status]} tone={item.status === "SENT_LOCAL" ? "var(--ct-text-primary)" : undefined} />
        {item.needs_manager && <Badge text="Manager approves" tone="var(--amber-light)" />}
        {item.source === "PLACEHOLDER" && <Badge text="Placeholder wording" tone="var(--amber-light)" />}
        {item.edited && <Badge text="Edited" />}
        <span style={{ color: "var(--ct-text-muted)" }}>
          {item.channel === "LETTER" ? "Letter" : "Email"} to {item.audience === "BROKER" ? "broker" : "customer"}
          {item.to_address ? ` · ${item.to_address}` : ""} · #{item.id}
        </span>
      </div>

      <Checks checks={item.checks} />

      {open ? (
        <>
          <input
            value={subject}
            onChange={(e) => setSubject(e.target.value)}
            className="w-full rounded-[var(--r-md)] border px-2 py-1 text-xs font-medium"
            style={fieldStyle}
            aria-label="Subject"
          />
          <textarea
            value={body}
            onChange={(e) => setBody(e.target.value)}
            rows={14}
            className="w-full rounded-[var(--r-md)] border px-2 py-1 text-xs font-mono leading-relaxed"
            style={fieldStyle}
            aria-label="Letter text"
          />
        </>
      ) : (
        <div className="rounded-[var(--r-md)] border p-2" style={{ borderColor: "var(--ct-border-default)" }}>
          <p className="font-medium mb-1" style={{ color: "var(--ct-text-primary)" }}>{item.subject}</p>
          <pre className="whitespace-pre-wrap font-mono text-xs leading-relaxed" style={{ color: "var(--ct-text-secondary)" }}>
            {item.body}
          </pre>
        </div>
      )}

      {open && (
        <div className="flex flex-wrap items-center gap-2">
          {dirty && (
            <button onClick={save} disabled={busy} className="px-3 py-1 rounded-[var(--r-md)] border font-medium disabled:opacity-50" style={btnStyle}>
              Save edits &amp; re-check
            </button>
          )}
          <button
            onClick={release}
            disabled={busy || dirty || item.blocked || managerBlock}
            title={
              dirty ? "Save your edits first" : item.blocked ? "Fix the items marked 'Must fix'" : managerBlock ? "A manager has to approve this letter" : ""
            }
            className="px-3 py-1 rounded-[var(--r-md)] font-medium disabled:opacity-40"
            style={primaryStyle}
          >
            Release to outbox
          </button>
          <input
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder="Reason to discard (optional)"
            className="rounded-[var(--r-md)] border px-2 py-1 text-xs w-56"
            style={fieldStyle}
          />
          <button onClick={discard} disabled={busy} className="px-2 py-1 rounded-[var(--r-md)] border disabled:opacity-50" style={btnStyle}>
            Discard
          </button>
          <span style={{ color: "var(--ct-text-muted)" }}>
            Local only — releasing does not email anyone.
            {managerBlock ? " A manager has to release this one." : ""}
          </span>
        </div>
      )}
      {!open && (
        <p style={{ color: "var(--ct-text-muted)" }}>
          {item.status === "SENT_LOCAL" ? "Released" : "Discarded"} by {item.reviewed_by ?? "—"}
          {item.reviewed_at ? ` on ${new Date(item.reviewed_at + "Z").toLocaleString()}` : ""}. Not emailed — there is no mail connection yet.
        </p>
      )}
      {err && <p style={{ color: "var(--danger-light)" }}>{err}</p>}
    </div>
  );
}

/** A call script, rendered for this account. Read on the call; nothing is saved. */
export function CallScript({ accountId, templateKey }: { accountId: number; templateKey?: string }) {
  const [s, setS] = useState<{ name: string; body: string; contact_hours: string; checks: CheckItem[] } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    api
      .get(`/collections/agent/accounts/${accountId}/preview`, { params: templateKey ? { template_key: templateKey } : {} })
      .then((r) => setS(r.data))
      .catch((e) => setErr(apiErrorMessage(e, "No script for this step")));
  }, [accountId, templateKey]);
  if (err) return <p className="text-xs" style={{ color: "var(--danger-light)" }}>{err}</p>;
  if (!s) return null;
  return (
    <div className="rounded-[var(--r-lg)] border p-3 text-xs space-y-1" style={{ borderColor: "var(--ct-border-default)" }}>
      <p className="font-medium" style={{ color: "var(--ct-text-primary)" }}>
        {s.name} <span style={{ color: "var(--ct-text-muted)" }}>· call only {s.contact_hours}</span>
      </p>
      <pre className="whitespace-pre-wrap font-sans leading-relaxed" style={{ color: "var(--ct-text-secondary)" }}>{s.body}</pre>
      <Checks checks={s.checks} />
    </div>
  );
}

import { useState } from "react";
import Link from "next/link";
import api from "../utils/api";
import { apiErrorMessage } from "../utils/apiError";
import { fieldStyle, primaryStyle } from "./LetterBits";

// Under a call's or email's conversation: the manager writes what the agent should do
// differently on every call. It goes to the Rulebook as a draft; the agent
// reads it there and nothing changes until a manager approves it.
export default function TeachRule({ channel = "call" }: { channel?: "call" | "email" }) {
  const one = channel === "email" ? "email" : "call";
  const example = channel === "email"
    ? "Thank them for the payment before anything else."
    : "Say the amount once; do not repeat it unless asked.";
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<number | null>(null);

  const add = async () => {
    setBusy(true);
    setError(null);
    try {
      const r = await api.post("/collections/agent/rules", { text });
      setSaved(r.data.id);
      setText("");
    } catch (e) {
      setError(apiErrorMessage(e, "The rule could not be added"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mt-3 space-y-1.5 text-xs" data-tour="teach-rule">
      <p className="font-medium" style={{ color: "var(--ct-text-primary)" }}>Teach the agent from this {one}</p>
      <p style={{ color: "var(--ct-text-muted)" }}>
        What should it do differently on every {one}? For example: &quot;{example}&quot; Write it for
        all customers; no names or numbers from this {one}.
      </p>
      <textarea
        value={text}
        onChange={(e) => setText(e.target.value)}
        rows={2}
        className="w-full rounded-[var(--r-md)] border px-2 py-1"
        style={fieldStyle}
        aria-label={`Rule for ${one}s`}
      />
      <div className="flex flex-wrap items-center gap-2">
        <button
          onClick={add}
          disabled={busy || text.trim().length < 5}
          className="px-2 py-0.5 rounded-[var(--r-md)] border text-xs disabled:opacity-50"
          style={primaryStyle}
        >
          {busy ? "Adding…" : "Add to the Rulebook"}
        </button>
        {saved && (
          <span style={{ color: "var(--success-light)" }}>
            Added as draft #{saved}.{" "}
            <Link href="/past-due/rules" className="underline">Open the Rulebook</Link> to have the agent read it and approve it.
          </span>
        )}
        {error && <span style={{ color: "var(--danger-light)" }}>{error}</span>}
      </div>
    </div>
  );
}

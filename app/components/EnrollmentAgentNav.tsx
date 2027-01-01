import Link from "next/link";
import { useRouter } from "next/router";

const LINKS = [
  { label: "Pending Enrollment", href: "/enrollment" },
  { label: "Batch History", href: "/enrollment/batches" },
  { label: "ERCOT Responses", href: "/enrollment/ercot" },
  { label: "Existing Customers", href: "/enrollment/existing" },
  { label: "Master Accounts", href: "/enrollment/masters" },
  { label: "Agent", href: "/enrollment/agent" },
  { label: "Agent Calls", href: "/enrollment/agent-calls" },
  { label: "Outside System", href: "/enrollment/outside" },
  { label: "Agent Rulebook", href: "/enrollment/agent-rules" },
];

const LINE = "1px solid var(--ct-border-default)";

/** The enrollment tabs on the agent's own pages, with its rulebook. */
export default function EnrollmentAgentNav() {
  const { pathname } = useRouter();
  return (
    <div className="flex flex-wrap gap-1 border-b mb-5" style={{ borderColor: "var(--ct-border-default)" }}>
      {LINKS.map((l) => (
        <Link
          key={l.href}
          href={l.href}
          className="px-4 py-2 text-sm font-medium rounded-t transition-colors -mb-px"
          style={
            pathname === l.href
              ? { background: "var(--ct-surface)", borderLeft: LINE, borderRight: LINE, borderTop: LINE, borderBottom: "1px solid var(--ct-surface)", color: "var(--accent-light)" }
              : { color: "var(--ct-text-muted)" }
          }
        >
          {l.label}
        </Link>
      ))}
    </div>
  );
}

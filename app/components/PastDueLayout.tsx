import React from "react";
import Layout from "./Layout";
import SectionNav, { SectionNavLink } from "./SectionNav";
import { openPastDueTour } from "./PastDueTour";
import { CirclePlay } from "lucide-react";
import { useRouter } from "next/router";
import { useEffect, useState } from "react";
import { isTester } from "../utils/auth";

interface Props {
  children: React.ReactNode;
  title?: string;
}

export default function PastDueLayout({ children, title }: Props) {
  const router = useRouter();
  const [tester, setTester] = useState(false);
  useEffect(() => setTester(isTester()), []);

  const isActive = (href: string) => {
    if (href === "/past-due")
      return router.pathname === "/past-due" && !router.query.track;
    if (href.includes("?track=")) {
      return (
        router.pathname === "/past-due" &&
        router.query.track === href.split("=")[1]
      );
    }
    return router.pathname === href;
  };

  const LINKS: SectionNavLink[] = [
    { label: "Today", href: "/past-due/today" },
    { label: "Calls", href: "/past-due/calls" },
    { label: "Replies", href: "/past-due/replies" },
    { label: "Outbox", href: "/past-due/outbox" },
    { label: "Letters", href: "/past-due/letters" },
    { label: "Rulebook", href: "/past-due/rules" },
    { label: "Practice", href: "/past-due/bench" },
    { label: "Dashboard", href: "/past-due", active: isActive("/past-due") },
    { label: "Active Accounts", href: "/past-due?track=ACTIVE", active: isActive("/past-due?track=ACTIVE") },
    { label: "Inactive / Collections", href: "/past-due?track=INACTIVE", active: isActive("/past-due?track=INACTIVE") },
    { label: "Approval Queue", href: "/past-due/approvals" },
    ...(tester ? [] : [{ label: "Import AR Sheet", href: "/past-due/upload" }]),
    { label: "ARR Exposure", href: "/past-due/reports/arr" },
    { label: "Aging Report", href: "/past-due/reports/aging" },
    { label: "ETF Open", href: "/past-due/reports/etf" },
  ];

  return (
    <Layout
      title={title}
      actions={
        <button
          type="button"
          onClick={openPastDueTour}
          data-tour="show-me-around"
          className="inline-flex items-center gap-1.5 whitespace-nowrap rounded-[var(--r-md)] border px-2.5 py-1 max-md:py-2 text-xs font-medium hover:bg-[var(--ct-surface-hover)]"
          style={{ borderColor: "var(--ct-border-default)", color: "var(--ct-text-secondary)" }}
        >
          <CirclePlay size={14} aria-hidden />
          Show me around
        </button>
      }
    >
      <div className="flex flex-col md:flex-row gap-0 -mx-6 -mt-6 min-h-full">
        <SectionNav links={LINKS} title="Past Due Portal" />
        <div className="flex-1 p-4 md:p-6 min-w-0">{children}</div>
      </div>
    </Layout>
  );
}

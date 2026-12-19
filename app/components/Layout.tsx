"use client";
import { useEffect, useState } from "react";
import { useRouter } from "next/router";
import { getUser, clearAuth, hasModule, User } from "../utils/auth";
import Sidebar, { findProductsForPath } from "./Sidebar";

interface LayoutProps {
  children: React.ReactNode;
  title?: string;
  /** Shown at the right end of the title bar. */
  actions?: React.ReactNode;
}

export default function Layout({ children, title, actions }: LayoutProps) {
  const router = useRouter();
  const [user, setUser] = useState<User | null>(null);
  const [blocked, setBlocked] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);

  useEffect(() => {
    if (!menuOpen) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setMenuOpen(false);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [menuOpen]);

  useEffect(() => {
    const initAuth = () => {
      const u = getUser();
      if (!u) {
        router.push("/login");
        return;
      }
      setUser(u);

      const products = findProductsForPath(router.pathname);
      setBlocked(products.length > 0 && !products.some(hasModule));
    };
    initAuth();
  }, [router, router.pathname]);

  const handleLogout = () => {
    clearAuth();
    router.push("/login");
  };

  return (
    <div className="flex min-h-screen" style={{ background: "var(--ct-canvas)" }}>
      <Sidebar user={user} onLogout={handleLogout} open={menuOpen} onClose={() => setMenuOpen(false)} />

      <div className="flex-1 min-w-0 flex flex-col">
        <div
          className={`px-4 py-2 md:px-6 md:py-3.5 shrink-0 flex items-center gap-2 ${title ? "" : "md:hidden"}`}
          style={{ background: "var(--ct-surface)", borderBottom: "1px solid var(--ct-border-subtle)" }}
        >
          <button
            type="button"
            onClick={() => setMenuOpen(true)}
            aria-label="Open the main menu"
            aria-expanded={menuOpen}
            aria-controls="main-menu"
            className="md:hidden -ml-2 p-2.5"
            style={{ color: "var(--ct-text-secondary)" }}
          >
            <svg width="20" height="20" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden>
              <path d="M3 5h14M3 10h14M3 15h14" />
            </svg>
          </button>
          {title ? (
            <h1 className="text-[15px] font-semibold" style={{ color: "var(--ct-text-primary)" }}>
              {title}
            </h1>
          ) : (
            <span className="text-[15px] font-semibold" style={{ color: "var(--ct-text-primary)" }}>ORBIC</span>
          )}
          {actions && <div className="ml-auto shrink-0">{actions}</div>}
        </div>
        <main className="flex-1 px-6 py-6" style={{ color: "var(--ct-text-primary)" }}>
          {blocked ? (
            <div className="text-center py-16">
              <p className="font-semibold text-lg" style={{ color: "var(--danger-light)" }}>
                Not available on your plan
              </p>
              <p className="text-sm mt-1" style={{ color: "var(--ct-text-muted)" }}>
                This section isn&apos;t included in your ORBIC subscription.
              </p>
            </div>
          ) : (
            children
          )}
        </main>
      </div>
    </div>
  );
}

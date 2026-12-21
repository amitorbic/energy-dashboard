import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useRouter } from "next/router";
import { Pause, Play, X } from "lucide-react";
import { getUser, isLoggedIn, isTester } from "../utils/auth";

// A moving tour of the Past Due pages. It lives in _app.tsx so the spotlight
// keeps moving while the page underneath changes. It only points: the page is
// inert while it runs, so no button on it can be pressed.

interface Step {
  /** Page to show, as in the menu link. */
  path: string;
  title: string;
  text: string;
  /** What to point at, best first. Falls back to the page's menu link. */
  targets?: string[];
  /** Hidden from testers, who can't open the page. */
  staff?: boolean;
}

const t = (name: string) => `[data-tour="${name}"]`;
const row = (name: string, head: string) => `${t(name)} tbody tr:first-child td[data-label="${head}"]`;

const TODAY = "/past-due/today";
const STEPS: Step[] = [
  { path: TODAY, title: "Today: start here", text: "Your work list. It shows every account that is past due and the one thing to do next for it. Open this page first each day." },
  { path: TODAY, targets: [t("run-day")], title: "Run the day", text: "The agent checks every account, decides the next step and writes the letters that are due. It runs by itself once a day; use this button to run it again. It never emails anyone or dials a phone." },
  { path: TODAY, targets: [t("how-it-decides")], title: "How it decides", text: "Opens the rules the agent follows: which step comes on which day, for active and for inactive accounts." },
  { path: TODAY, targets: [t("today-stats")], title: "The day at a glance", text: "How many accounts need work today, how many are red flags, how much they owe, and how many have no email or phone yet." },
  { path: TODAY, targets: [t("today-filters")], title: "Find the right accounts", text: "Today is work due now, Upcoming comes later, Waiting is on hold. Narrow it to red flags, active or inactive, or type a customer name." },
  { path: TODAY, targets: [t("today-needs")], title: "Needs a person for", text: "The agent does what it can. These buttons show what is left for you: drafts to read, calls, disconnect reviews, or a missing contact." },
  { path: TODAY, targets: [row("today-steps", "Next step"), t("today-steps")], title: "Next step", text: "What to do for this account, when it is due, and why the agent chose it. Click the customer's name to open the whole account." },
  { path: TODAY, targets: [row("today-steps", "Record"), t("today-steps")], title: "Do it, then record it", text: "Read the drafted email, open the call script, or say what happened: talked, no answer, promise to pay. The agent then picks the next step. Demo accounts also have a test call, where you play the customer." },
  { path: "/past-due/calls", targets: [t("calls")], title: "Calls", text: "Every call the agent made, with the result and the full conversation. Calls that need a person are on top. Press Mark handled when you have dealt with one." },
  { path: "/past-due/replies", targets: [t("reply-try")], title: "Replies: try an email", text: "Paste an email as if a customer wrote it, or pick an example. The agent reads it and drafts an answer. Use made-up emails only." },
  { path: "/past-due/replies", targets: [t("reply-list")], title: "Emails the agent read", text: "What each customer wanted and what the agent did about it. The ones that need a person are on top." },
  { path: "/past-due/rules", targets: [t("rules-add")], title: "Rulebook: teach the agent", text: "Write a rule in plain words. The agent says how it understood it and what it would change on the test accounts. Nothing changes until a manager approves." },
  { path: "/past-due/rules", targets: [t("rules-settings")], title: "What the rules have set", text: "The agent's settings and which rule set each. A rule can only move a setting inside its allowed range; the law's parts are locked." },
  { path: "/past-due/rules", targets: [t("rules-ai")], title: "Which AI reads", text: "The AI on your own server keeps everything there. The cloud AI is faster. An admin picks one for the company." },
  { path: "/past-due/outbox", targets: [t("outbox-tabs")], title: "Outbox", text: "Every letter the agent wrote. Start with the ones that need review: open one, correct it if needed, then release or discard it. Released letters are only saved here; nothing is emailed yet." },
  { path: "/past-due/letters", targets: [t("letters")], title: "Letters", text: "The wording of every letter and call script. Press Wording to read one. A manager can set some letters to Auto, so they skip the review." },
  { path: "/past-due", targets: [t("dash-cards")], title: "Dashboard", text: "The whole picture: how many accounts are past due, the total at risk, approvals waiting, and what was resolved this month." },
  { path: "/past-due", targets: [t("dash-filters")], title: "Search all accounts", text: "Find any account by name, ESIID or account number, or filter by stage and risk tier. Click a row in the list below to open it." },
  { path: "/past-due?track=ACTIVE", title: "Active Accounts", text: "Customers who still have service with us. They get a reminder, then a final reminder, and can reach a disconnect notice." },
  { path: "/past-due?track=INACTIVE", title: "Inactive / Collections", text: "Customers who have left and still owe a final bill. They get final bill notices and a demand letter." },
  { path: "/past-due/approvals", title: "Approval Queue", text: "Serious steps wait here for a yes or no, such as a disconnect notice or a promise to pay after the disconnect date. Nothing goes ahead until someone decides." },
  { path: "/past-due/upload", staff: true, title: "Import AR Sheet", text: "Upload the weekly AR sheet here. Balances and days late come from it, so the work list is only as fresh as the last upload." },
  { path: "/past-due/reports/arr", title: "ARR Exposure", text: "How much money is at risk, split by customer type, broker and risk, with the largest balances listed." },
  { path: "/past-due/reports/aging", title: "Aging Report", text: "How old the debt is, and whether it is growing or shrinking from week to week." },
  { path: "/past-due/reports/etf", title: "ETF Open", text: "Early termination fees that are still open: customers who left before their contract ended." },
  { path: TODAY, targets: [t("show-me-around")], title: "That's everything", text: "Start with Today and work down the list. Press Show me around on any Past Due page to see this again." },
];

// The account page needs an account to open, so it is only in "Just this page".
const ACCOUNT_STEPS: Omit<Step, "path">[] = [
  { targets: [t("acct-info")], title: "The account", text: "Who the customer is, their stage, and how many days late they are. Edit changes the stage by hand." },
  { targets: [t("acct-balance")], title: "Balance", text: "What they owe for usage, any early termination fee, and what they have paid." },
  { targets: [t("acct-actions")], title: "Actions", text: "Add a note or change the stage. For active accounts you can also ask for a disconnect notice here; it goes to the Approval Queue first." },
  { targets: [t("acct-timeline")], title: "Activity timeline", text: "Everything that has happened on this account: letters, calls, notes and payments." },
];

const OPEN_EVENT = "past-due-tour";
export const openPastDueTour = () => window.dispatchEvent(new Event(OPEN_EVENT));

const seenKey = () => `past-due-tour-seen-${getUser()?.user_id ?? ""}`;
const seen = () => {
  try { return localStorage.getItem(seenKey()) === "1"; } catch { return true; }
};
const markSeen = () => {
  try { localStorage.setItem(seenKey(), "1"); } catch { /* private window: it will offer again */ }
};

const calm = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const readMs = (s: Step) => 2500 + s.text.split(" ").length * 300;

const visible = (sel: string) =>
  [...document.querySelectorAll<HTMLElement>(sel)].find((e) => e.getClientRects().length > 0);

type Box = { x: number; y: number; w: number; h: number };
const PAD = 6;
const GAP = 14;

/** Spotlight for an element, cut to the part that is on screen. */
function lightBox(el: HTMLElement): Box {
  const r = el.getBoundingClientRect();
  const x = Math.max(4, r.left - PAD);
  const y = Math.max(4, r.top - PAD);
  return {
    x, y,
    w: Math.max(0, Math.min(window.innerWidth - 4, r.right + PAD) - x),
    h: Math.max(0, Math.min(window.innerHeight - 4, r.bottom + PAD) - y),
  };
}

/** Wide tables scroll sideways in their own box: bring a column there into view. */
function scrollSideways(el: HTMLElement) {
  for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
    if (p.scrollWidth <= p.clientWidth || !/auto|scroll/.test(getComputedStyle(p).overflowX)) continue;
    const r = el.getBoundingClientRect();
    const box = p.getBoundingClientRect();
    if (r.right > box.right) p.scrollLeft += Math.min(r.right - box.right, r.left - box.left);
    else if (r.left < box.left) p.scrollLeft += r.left - box.left;
    return;
  }
}

/** Where the caption goes: the first side with room, else a corner over the target. */
function cardSpot(light: Box | null, w: number, h: number) {
  const W = window.innerWidth;
  const H = window.innerHeight;
  if (!light) return { x: (W - w) / 2, y: (H - h) / 2 };
  const clampX = (x: number) => Math.min(Math.max(12, x), W - w - 12);
  const clampY = (y: number) => Math.min(Math.max(12, y), H - h - 12);
  const right = light.x + light.w;
  const bottom = light.y + light.h;
  if (W < 768) {
    // phones: docked to the bottom, or the top when the target is down there
    return { x: (W - w) / 2, y: bottom + GAP > H - h - 12 && light.y > h + 24 ? 12 : H - h - 12 };
  }
  if (bottom + GAP + h + 12 <= H) return { x: clampX(light.x), y: bottom + GAP };
  if (right + GAP + w + 12 <= W) return { x: right + GAP, y: clampY(light.y) };
  if (light.x - GAP - w >= 12) return { x: light.x - GAP - w, y: clampY(light.y) };
  if (light.y - GAP - h >= 12) return { x: clampX(light.x), y: light.y - GAP - h };
  return { x: W - w - 24, y: H - h - 24 };
}

export default function PastDueTour() {
  const router = useRouter();
  // null = closed, -1 = the welcome card
  const [at, setAt] = useState<number | null>(null);
  const [steps, setSteps] = useState<Step[]>([]);
  const [playing, setPlaying] = useState(false);
  const [ready, setReady] = useState(false);
  const card = useRef<HTMLDivElement>(null);
  const light = useRef<HTMLDivElement>(null);
  const main = useRef<HTMLButtonElement>(null);

  const inPastDue = router.pathname.startsWith("/past-due");
  const on = at !== null && inPastDue;
  const step = on && at >= 0 ? steps[at] : undefined;
  const last = at === steps.length - 1;

  const close = useCallback(() => {
    markSeen();
    setAt(null);
    setPlaying(false);
  }, []);
  const go = useCallback((n: number) => { setReady(false); setAt(n); }, []);
  const next = useCallback(() => (last ? close() : go((at ?? 0) + 1)), [at, last, close, go]);
  const byHand = (n: number) => { setPlaying(false); go(n); };

  const start = (onlyHere: boolean) => {
    const here = router.asPath;
    const list = !onlyHere
      ? STEPS.filter((s) => !s.staff || !isTester())
      : router.pathname === "/past-due/[id]"
        ? ACCOUNT_STEPS.map((s) => ({ ...s, path: here }))
        : STEPS.filter((s) => s.path === here && s.targets?.[0] !== t("show-me-around"));
    markSeen();
    setSteps(list);
    setPlaying(!calm());
    go(0);
  };
  const hasPageSteps = router.pathname === "/past-due/[id]" || STEPS.some((s) => s.path === router.asPath);

  // Offer it once to each person, and whenever they ask
  useEffect(() => {
    const open = () => { setPlaying(false); setAt(-1); };
    window.addEventListener(OPEN_EVENT, open);
    const first = inPastDue && isLoggedIn() && !seen() ? setTimeout(open, 700) : undefined;
    return () => { window.removeEventListener(OPEN_EVENT, open); clearTimeout(first); };
  }, [inPastDue]);

  // Open the step's page. If the browser goes anywhere else, the tour ends.
  const path = step?.path;
  useEffect(() => {
    if (!path) return;
    const landed = (url: string) => { if (url !== path) close(); };
    router.events.on("routeChangeComplete", landed);
    if (router.asPath !== path) router.push(path);
    return () => router.events.off("routeChangeComplete", landed);
    // asPath is left out: only a new step may navigate
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path, close]);

  // While it runs, the page underneath can't be clicked, tabbed to or read out
  useEffect(() => {
    if (!on) return;
    const page = document.getElementById("__next");
    const back = document.activeElement as HTMLElement | null;
    if (page) page.inert = true;
    main.current?.focus();
    return () => {
      if (page) page.inert = false;
      (back?.isConnected && back !== document.body ? back : visible(t("show-me-around")))?.focus({ preventScroll: true });
    };
  }, [on]);

  useEffect(() => {
    if (!on) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") close();
      else if (at >= 0 && e.key === "ArrowRight") { setPlaying(false); next(); }
      else if (at > 0 && e.key === "ArrowLeft") { setPlaying(false); go(at - 1); }
    };
    const onHide = () => document.hidden && setPlaying(false);
    window.addEventListener("keydown", onKey);
    document.addEventListener("visibilitychange", onHide);
    return () => {
      window.removeEventListener("keydown", onKey);
      document.removeEventListener("visibilitychange", onHide);
    };
  }, [on, at, next, go, close]);

  // Follow the target every frame: the page loads, scrolls and changes size under it
  const pos = useRef<{ light: Box; card: { x: number; y: number } } | null>(null);
  useLayoutEffect(() => {
    if (!on) { pos.current = null; return; }
    const still = calm();
    const began = performance.now();
    let frame = 0;
    let lastFrame = began;
    let shownReady = false;
    let target: HTMLElement | undefined;
    let before = "";
    let spot: { x: number; y: number } | null = null;

    const tick = () => {
      frame = requestAnimationFrame(tick);
      const clock = performance.now();
      const ease = 1 - Math.exp((lastFrame - clock) / 110); // same speed at any frame rate
      lastFrame = clock;
      if (!card.current || !light.current) return;
      const loaded = !step || router.asPath === step.path;
      const wants = !step ? [] : [...(step.targets ?? []), `[data-tour-nav="${step.path}"]`, "[data-tour-nav-toggle]"];
      let found: HTMLElement | undefined;
      let rank = 0;
      if (loaded) for (; rank < wants.length && !found; rank++) found = visible(wants[rank]);

      if (found && found !== target) {
        scrollSideways(found);
        const r = found.getBoundingClientRect();
        const H = window.innerHeight;
        const above = window.innerWidth < 768 ? 72 : Math.max(72, (H - r.height) / 2 - 80);
        window.scrollTo({ top: window.scrollY + r.top - above, behavior: still ? "auto" : "smooth" });
      }
      target = found;
      if (step && !shownReady && loaded && ((found && (rank === 1 || !step.targets)) || clock - began > 4000)) {
        shownReady = true;
        setReady(true);
      }

      const box = found ? lightBox(found) : null;
      // move the caption only once the page has stopped scrolling
      const now = JSON.stringify([box, card.current.offsetHeight, window.innerWidth, window.innerHeight]);
      if (!spot || (now === before && (box || !step))) spot = cardSpot(box, card.current.offsetWidth, card.current.offsetHeight);
      before = now;

      const goal = box ?? { x: window.innerWidth / 2, y: window.innerHeight / 2, w: 0, h: 0 };
      if (!pos.current || still) pos.current = { light: { ...goal }, card: { ...spot } };
      const near = (a: number, b: number) => (Math.abs(b - a) < 0.5 ? b : a + (b - a) * ease);
      const p = pos.current;
      p.light = { x: near(p.light.x, goal.x), y: near(p.light.y, goal.y), w: near(p.light.w, goal.w), h: near(p.light.h, goal.h) };
      p.card = { x: near(p.card.x, spot.x), y: near(p.card.y, spot.y) };
      Object.assign(light.current.style, {
        transform: `translate(${p.light.x}px, ${p.light.y}px)`,
        width: `${p.light.w}px`,
        height: `${p.light.h}px`,
      });
      card.current.style.transform = `translate(${p.card.x}px, ${p.card.y}px)`;
    };
    tick();
    return () => cancelAnimationFrame(frame);
  }, [on, step, router]);

  // Move on by itself once there has been time to read
  const running = playing && ready && !!step && !last;
  useEffect(() => {
    if (!running || !step) return;
    const id = setTimeout(next, readMs(step));
    return () => clearTimeout(id);
  }, [running, step, next]);

  if (!on) return null;

  const solid = { background: "var(--accent-light)", color: "var(--accent-light-on-solid)" };
  const plain = { borderColor: "var(--ct-border-default)", color: "var(--ct-text-secondary)" };
  const btn = "rounded-[var(--r-md)] px-3 py-1.5 max-md:py-2.5 text-sm font-medium";

  return createPortal(
    <>
      <div className="fixed inset-0 z-[60]" aria-hidden />
      <div
        ref={light}
        aria-hidden
        className="fixed left-0 top-0 z-[61] pointer-events-none rounded-[var(--r-md)]"
        style={{ boxShadow: "0 0 0 200vmax rgba(10, 15, 26, 0.6)" }}
      >
        {step && <div className="tour-ring absolute inset-0 rounded-[var(--r-md)] border-2" style={{ borderColor: "var(--accent-dark)" }} />}
      </div>
      <div
        ref={card}
        role="dialog"
        aria-modal="true"
        aria-labelledby="tour-title"
        aria-describedby="tour-text"
        className="fixed left-0 top-0 z-[62] w-[360px] max-w-[calc(100vw-24px)] rounded-[var(--r-lg)] overflow-hidden"
        style={{ background: "var(--ct-surface)", color: "var(--ct-text-primary)", boxShadow: "0 16px 40px rgba(10, 15, 26, 0.35)" }}
      >
        {step && (
          <div className="h-1" style={{ background: "var(--ct-border-subtle)" }} aria-hidden>
            <div
              key={`${at}-${running}`}
              className={running ? "tour-progress h-full origin-left" : "h-full origin-left"}
              style={{ background: "var(--accent-light)", animationDuration: `${readMs(step)}ms`, transform: "scaleX(0)" }}
            />
          </div>
        )}
        <div className="p-4">
          <div aria-live="polite">
            <div className="flex items-start justify-between gap-3">
              <h2 id="tour-title" className="text-base font-semibold">{step ? step.title : "New to Past Due?"}</h2>
              <button type="button" onClick={close} aria-label="Close the tour" className="-mt-1.5 -mr-1.5 p-2 max-md:p-3 max-md:-mt-2.5 max-md:-mr-2.5" style={{ color: "var(--ct-text-secondary)" }}>
                <X size={16} aria-hidden />
              </button>
            </div>
            <p id="tour-text" className="mt-1 text-sm leading-relaxed" style={{ color: "var(--ct-text-secondary)" }}>
              {step
                ? step.text
                : "This tour shows what each option is for. It moves by itself and takes about four minutes; you can pause or stop at any time. It only points at things, so nothing gets sent or changed."}
            </p>
          </div>

          {step ? (
            <div className="mt-4 flex items-center gap-2">
              <span className="text-xs tabular-nums" style={{ color: "var(--ct-text-secondary)" }}>{at + 1} of {steps.length}</span>
              {!last && (
                <button type="button" onClick={() => setPlaying((p) => !p)} className="inline-flex items-center gap-1 p-1.5 max-md:py-2.5 text-xs" style={{ color: "var(--ct-text-secondary)" }}>
                  {playing ? <Pause size={13} aria-hidden /> : <Play size={13} aria-hidden />}
                  {playing ? "Pause" : "Play"}
                </button>
              )}
              <span className="ml-auto flex gap-2">
                {at > 0 && <button type="button" onClick={() => byHand(at - 1)} className={`${btn} border`} style={plain}>Back</button>}
                <button ref={main} type="button" onClick={() => { setPlaying(false); next(); }} className={btn} style={solid}>{last ? "Done" : "Next"}</button>
              </span>
            </div>
          ) : (
            <div className="mt-4 flex flex-wrap gap-2">
              <button ref={main} type="button" onClick={() => start(false)} className={btn} style={solid}>Start the tour</button>
              {hasPageSteps && <button type="button" onClick={() => start(true)} className={`${btn} border`} style={plain}>Just this page</button>}
              <button type="button" onClick={close} className={btn} style={{ color: "var(--ct-text-secondary)" }}>Not now</button>
            </div>
          )}
        </div>
      </div>
    </>,
    document.body,
  );
}

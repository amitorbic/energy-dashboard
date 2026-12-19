# Collections Agent System — Design (draft)

Status: draft for review, 2026-12-18. Nothing here is built yet. No schema
changes have been made; any table below becomes a numbered migration (see
`CLAUDE.md` / `docs/DB_MIGRATIONS.md`) only once approved.

## 1. Goal

Replace a 4–5 person collections desk with agents that work the weekly AR
file the way that desk did for 10 years — call, email, code the outcome,
set the follow-up, escalate — with humans only approving exceptions.

It has to work for **any REP**, not one billing system. The only real
source we have today is one REP on **iSigma (now ESG)**, so generality is
proved with synthetic variants of that data (renamed/reordered columns,
other aging layouts, other code sets), not assumed.

## 2. What the historical desk actually did (source of truth)

From the iSigma documentation, reason-code SOP, AR files and ~95 weekly
"Action Reason Code" emails (Jan 2019 – Feb 2022, ~22k coded notes):

1. Billing system exports a weekly **AR file**: customer id, premise id
   (ESIID), names/company, invoice/payment/adjustment totals, total due,
   current due, aging buckets (0–10, 11–30, 31–60, 61–90, 91–120, 121–150,
   151–180, 180+), days past due, due date, broker, assigned CSR, risk
   flag, **CATEGORY**, remarks.
2. Accounts are split across CSRs; each works their list by phone first,
   email when no answer.
3. Every touch is documented in iSigma as **Action + Reason code** plus a
   **FUDT** (follow-up date) and free-text note.
4. Team lead reviews daily: which accounts were touched, which are
   missing a code or FUDT.
5. Weekly summary: accounts and outstanding $ per CATEGORY, share of
   total ("CE%"), top-50 customers with remarks.

### 2.1 Code vocabulary

`<ACTION 2><REASON 2>`, e.g. `TBLM`.

Action = channel + party. Channel: `T` phoned out, `C…` called in,
`E…` we emailed, `…E` they emailed. Party: `B`/`C` customer, `G`
guarantor, `A` attorney, `V` broker, `D` TDSP, `O` other.

Reason codes (~75, 8 groups) each carry an owner and a FUDT rule. The ones
that drive collections:

| Reason | Meaning | FUDT |
|---|---|---|
| LM / NA / BZ | Left message / no answer / busy | next bd / next bd / same day |
| PP | Promise to pay | day after promise date (which dates are allowed: 2.2) |
| PS | Payment sent (check no., date, amount confirmed) | 5 bd |
| PY / PD | Payment plan sent / plan applied | next bd / closes |
| PC / CC | Paid ACH / card | closes |
| CF | Cash flow hardship (approval) | short ≤5 bd; long on approval |
| BK / OB / CA | Bankruptcy / out of business / deceased-legal | same–2 bd / TL |
| NI / BI / TD / RR | Invoice resend / billing issue / TDSP dispute / re-read | due date / 2 bd / 5 bd / 5 bd |
| DN / DC / RN | DNP notice sent / disconnected no response / reconnect requested | next bd / next bd / due date |
| SK / WC | Skip trace / wrong contact | next bd |
| SE / WO / LA / LC | Settlement / write-off / late-fee adj / LC credit | manager only |
| DL / FL / LE | Demand letter / final letter / legal (no calls) | — |

Observed volumes: LM+NA ≈ 38% of all touches; median gap after TBLM/TBNA
is 1 day, TBPP 3, TBPS 4, TBPC 7.

### 2.2 SOP rules that become hard rules (never an LLM decision)

- **DNP gate**: ≥10 days past due AND customer called 2–3 times AND
  emailed AND alternate contact searched AND broker emailed → only then a
  DNP notice, sent to customer **and** broker.
- **Promise to pay** (decided 2026-12-19) → the due date never moves and the
  past-due steps continue. By account type:
  - *Active*: the date must fall before the DNP date (day 10 past due, or the
    disconnect date once the notice is out). The DNP does not wait for it.
  - *Active, on or after the DNP date*: offer a payment plan with a payment now,
    or ask a manager to approve the date. The DNP waits only once that first
    payment is in, or the manager approves; after the date it goes ahead.
  - *Inactive*: any date, no approval.
- **Billing dispute** (decided 2026-12-19) → not collections work. Operations
  handles it: explain the bill, request a meter re-read from the TDSP, send the
  result, and credit any error on the next bill; the bill stays due meanwhile.
  Collections keeps its normal steps; only a DNP waits while the review is open
  (`is_disputed` on the account).
- **Dispute of terms / final bill** → ask for it in writing (old SOP also said
  to stop calling; replaced by the rule above);
  mark Do-Not-Call once approved.
- **No answer / left message** → email customer and broker.
- **Legal (LE)** → no collection contact.
- **Settlement, write-off, late-fee/credit adjustments** → manager approval.
- Plus regulatory rules per market (PUC notice periods, critical-care /
  medically-necessary, calling hours, consent, contact frequency).

### 2.3 Customer segment and risk rules (from the operator)

- **Business type from name**: classify each customer by company name
  into a segment (restaurant/food, apartments/property mgmt, retail,
  salon/spa, medical, church/non-profit, auto, office/professional,
  manufacturing/industrial, hospitality, school/daycare, government,
  residential, other). Segment drives cadence, risk score and templates,
  and gives a new REP useful priors before it has its own history.
  Rules/keywords first (cheap, explainable); LLM only for the leftovers,
  and its answer is cached per normalized name.
- **Residential**: almost always on autopay.
  - On autopay and the payment **bounces** → red flag.
  - **Not** on autopay and late → red flag immediately.
  Needs an autopay flag and payment-return events from the billing feed;
  if the AR file lacks them, the mapping asks for them.

## 3. Architecture — four layers

```
 AR file ─► [1 Intake agent] ─► snapshots + accounts ─► [2 Playbook engine]
                                                           │  next action + FUDT
                                                           ▼
                                  approvals ◄── [3 Outreach agents] ─► email / call / SMS
                                                           │  outcome code
                                                           ▼
                                              [4 Learning] (measured experiments)
```

### Layer 1 — Data intake agent

Problem today: `process_ar_import` ignores the mapped Track column and
derives ACTIVE/INACTIVE from stage only; the saved mapping points ESIID at
`CUST ID` (real ESIID is `PREMISE ID`), which caused the duplicates.

Design:
1. **Profile** every upload: header names, value shapes (17/22-digit
   ESIID, 10-digit customer id, money, date, short codes, enums), aging
   bucket pattern, totals.
2. **Propose a mapping** onto a canonical AR schema with a confidence per
   field and the evidence (“22-digit and 17-digit numbers → ESIID”).
   Identity fields (ESIID, customer id) must be confirmed by shape, not
   header name.
3. **Human approves once.** The mapping is saved per tenant + **layout
   fingerprint** (sorted normalized headers). Same fingerprint next week →
   auto-apply. New/missing/renamed column, or a shape change → flag drift
   and ask again for only the changed fields.
4. **Value maps** for enums too (CATEGORY, CUSTOMER STATUS, Track): e.g.
   `I` → inactive, `Paid`, `No Response/LVM` → canonical state.
5. **Dry-run reconciliation** before commit: row count, total due vs. sum
   of buckets, new / changed / gone accounts, duplicate keys, accounts
   whose balance moved without a payment.
6. **Weekly snapshots**, never overwrite: `ar_snapshot` (one per upload)
   + `ar_snapshot_line`; the working account row is derived from the
   latest snapshot. That gives payment detection (balance dropped),
   roll-rate (moved to an older bucket) and history for learning.

Canonical account state comes from CATEGORY + days past due + aging +
customer status, falling back to stage only when none are mapped.

**Checked against history (Dec 2026).** `api/utils/ar_intake.py` was run, with no human input, over 316 weekly AR attachments (2014-03 → 2022-01). Summary:

| Outcome | Sheets | What it means |
|---|---|---|
| Exact match to an approved layout | 289 | No action needed. |
| Approved layout plus small drift | 22 | Stray hand-typed columns ("please call", "DNP fee", "ach"), or 61-90+ aging columns dropped some weeks. Drift is reported and the mapping is reused (`match_layout` similarity ≥ 0.8). |
| New layout needing approval | 2 | The standard iSigma export, and a one-off collector worksheet (account number with no ESIID, sheet kind `partial`). |
| Rejected as `not_ar` | 3 | Pricing and settlement sheets sent by mistake. |
| Unreadable | 1 | No header row found. |

- **Mapping accuracy:** every column of the standard layout mapped correctly at full confidence. PREMISE ID → esiid and CUST ID → account_number.
- **Aging gap:** where a week's sheet stops at 31-60, balances older than that are reported as "older than last bucket", not as a mismatch.
- **Segments:** 9,502 distinct customer names were classified. The largest groups are office/professional 2,996, residential 1,831, restaurant 803, industrial 559, apartments 551. 58% of names were low-confidence and go to the AI pass.

**Safety rule learned the hard way:** the history export pulled attachments by subject keyword. Old phishing mail ("Past due invoice", "proforma invoice.xlsx") matched and Defender caught three macro droppers. Any intake from a mailbox must therefore:
- accept only allow-listed sender domains;
- treat every attachment as untrusted, parsing cell values only and never opening it in Office;
- reject files containing macros or OLE objects before parsing.

### Layer 2 — Playbook engine

Tenant-configurable data, not code:
- **Code set**: action and reason codes, groups, owners, FUDT rule
  (`next_bd`, `same_day`, `n_bd`, `promise_date+1`, `due_date`, `none`).
  Seeded from the iSigma set above; another REP can import theirs.
- **Stage rules**: DPD/aging/state → which actions are allowed next.
- **Contact cadence**: e.g. LM → retry next bd, after 2–3 misses email
  customer + broker, then skip-trace.
- **Hard compliance rules** (section 2.2) live in code with tests, and the
  engine refuses any action that breaks them regardless of who asks.

Output per account per day: next action, channel, party, due date, and
the reason it was chosen. This becomes the agents' work queue and the
human desk's view.

### Layer 3 — Outreach agents

- **Email agent**: templated per reason (reminder, LM follow-up, broker
  notice, invoice resend, DNP notice). LLM may personalise wording;
  amounts, dates and legal text are filled from data, never generated.
- **Call agent** (voice, later): scripted flows for reminder, promise to
  pay, payment-sent verification (check no./date/amount), dispute capture.
- **Inbound**: replies classified into reason codes (PS, PP, dispute,
  wrong contact, BK…). Low confidence → human.
- Every touch writes **one action+reason code + FUDT + note** — the same
  vocabulary the human desk used, so history and agent work are
  comparable.
- Approval queue (existing `collections_approval_queue`) for DNP,
  settlements, write-offs, long-term cash flow, anything off-script.

### Layer 4 — Learning

Not free-form “self-learning”: measured experiments on outcomes.
- Baselines from history: P(pay | PP) by days, LM → contact rate by
  retry count, time-to-pay by aging bucket, channel effectiveness.
- A/B on cadence, timing, template; promote winners by rule.
- Promise-kept scoring per customer feeds prioritisation.

### Daily run (built, local only)

`controllers/collections_daily.py` ties layers 2 and 3 together. Started by the
"Run the day" button on the Today page, or by `run_collections_daily.py` on a
schedule (`ecosystem.collections.config.js`, not installed anywhere yet).

- Decides every open account, drafts each letter that is due, updates waiting
  drafts nobody edited, and releases the templates set to Automatic when every
  check passes. Released letters go to the outbox table; nothing is emailed.
- At most one customer letter per account per day. Safe to run twice.
- A call or broker notice nobody did is skipped once the next step is due, after
  at least one working day on the list (`collections_playbook.lapsed`).
- No letters when the AR sheet is more than 8 days old. An account missing from
  the latest sheet goes to Waiting (`HOLD_SHEET`): it may be paid.
- Never: calls, DNP or disconnect steps, releasing demand letters, a draft a
  person discarded.
- Each run is kept in `collections_agent_runs` (063). What is left for people is
  grouped by reason on the Today page.

### Test call (built, local only)

The agent makes the call itself. For now it runs in the browser ("Test call" on
the Today page): a person plays the customer, by microphone or typing. No phone
is dialed, and the server refuses every account that is not `DEMO-`, because the
conversation goes to OpenAI and Cartesia.

- Listening and thinking: OpenAI (`COLLECTIONS_CALL_MODEL`, default `gpt-4.1`).
  Voice: Cartesia when `CARTESIA_API_KEY` is set, otherwise OpenAI's; the screen
  says which. Optional: `CARTESIA_VOICE_ID`, `CARTESIA_MODEL`.
- `utils/collections_call.py` holds the rules. The AI is not given the debt until
  the right person has confirmed, and every reply is checked before it is spoken
  (amounts, threats, card numbers, promises that service stays on).
- The agent is called Siya (`COLLECTIONS_AGENT_NAME`) and speaks with Cartesia's Siya
  voice. The greeting gives a name and company and does not say it is automated;
  asked, it says it is an AI assistant, and `check_reply` stops any claim to be a
  person. Open for the legal check: whether the greeting must say it is an AI voice.
- Speed: a first word about 1.2 s after the customer stops, the answer after 2-3 s.
  The page sends the speech to be read after 0.15 s of quiet (`/hear`, changes
  nothing) and keeps listening; 0.9 s of quiet ends the turn (`PAUSE_MS` in
  `TestCall.tsx`; 0.8 s cut a test speaker off). If the answer is not ready, a short
  "Okay." (`FILLERS`) covers the wait. The voice plays while it is being made
  (`/speech`). A plain yes to the greeting needs no AI, and a plain allowed date
  gets a fixed answer.
- Cartesia refused four voice requests at once on the current plan: check the limit
  before making many calls at the same time.
- Languages: English and Spanish. She switches when the customer speaks or asks for
  Spanish, and back. Same rules and checks in both; notes for the team stay in English.
  A recorded call saves the language on the account (065), so the next one opens in it.
  Any other language: she asks once to go on in English or Spanish (it may be background
  talk), then hands the account to a person with the language noted. Letters are English
  only. Open: a fluent speaker's review, and Texas rules on Spanish notices.
- Voice choice on the test panel: Practice (OpenAI, the default, no Cartesia credits),
  Siya (Cartesia) or off. Finished sounds are kept on disk and reused.
  Optional: `CARTESIA_VOICE_ID_ES`.
- Every demo account not due for a call has "Practice call": nothing is recorded.
- A customer who asks for a payment plan gets one: part today, the rest on a day.
- Promises follow the same rule as everywhere else: before the DNP date, or a
  plan with money today, or a manager's approval. Refused dates are remembered.
- Results land on the account as "Call agent". A lawyer or bankruptcy holds the
  account (`HOLD_LAWYER`) until a person marks it handled on the Calls page.
  "Stop calling" stops all later calls; letters continue. After three unreached
  calls the step counts as no answer.
- Calls are kept in `collections_calls` (064); long digit runs are never stored.
- The daily run does not place calls. Before real calls: a phone provider, a legal
  check of AI-voice calls (prior consent, Texas rules) and approved call wording.

### Reading replies (built, local only)

The agent reads a customer's email, acts on the account and drafts the answer. No
mailbox is connected: an email is pasted on the Replies page, and the server refuses
every account that is not `DEMO-`, because the text goes to OpenAI.

- The AI only fills in a fixed form about the email (`SCHEMA` in
  `utils/collections_reply.py`). `decide()` there applies the rules, and the answer is
  always a fixed letter. Instructions inside an email go to a person.
- The mail the customer answered is cut off first, so our own words are not read as
  theirs, and long digit runs are removed before anything is stored or sent to the AI.
- Promises follow the same rule as on a call. No day, a day that is too late or part of
  the balance: nothing is saved and the answer asks for full payment or a plan. No money
  at all until a later day, with a reason: a manager decides.
- Already paid: a person checks the payment. Billing question: passed to a person for
  Operations, the steps go on. Wrong person, "stop writing", another language, or
  anything unclear: a person, with no answer drafted.
- A lawyer or bankruptcy holds the account (`HOLD_LAWYER`) until marked handled. While
  it is held no customer letter can be released, also one drafted before.
- "Stop calling" in an email stops calls, like on a call. "Stop writing" goes to a
  person but does not stop the letters by itself.
- Spanish emails are read; the drafted answer is in English.
- Answers (`REPLY_*` templates) are placeholder wording and always wait for a person.
- Emails are kept in `collections_replies` (066). Optional: `COLLECTIONS_REPLY_MODEL`.
- Open before real emails: where they come from (mailbox), matching an email to an
  account, and whether real text may go to OpenAI or needs an AI on our own server.

## 3.5 What 7 years of weekly AR says (2015-2021)

Source: 310 weekly AR sheets, with 115,524 account-weeks across 23,038 accounts. The work ran locally: the scripts write `Desktop/Customer_csr/analysis/ar_history.sqlite`. "Off the list" means the account no longer appears on the past-due sheet. Below 90 DPD that almost always means it paid. At 90+ it mostly means a write-off or a hand-off.

**Caveat:** these rates already include the desk's calls, emails and DNP threats. They show what happened with the old process, not what happens if nobody acts. Separating the effect of the outreach needs the ASAP/DNP lists joined in (next step).

**Account key.** Every CUST ID has exactly one ESIID. 1,144 ESIIDs carry more than one CUST ID, because a premise changes hands. So an account is keyed by **(customer id, ESIID)**, never by ESIID alone. Keying by ESIID would merge a new tenant into the previous tenant's debt.

**Off the list within 4 weeks, by DPD band:**

| DPD now | Off the list in 4 weeks | Week-to-week: gets worse |
|---|---|---|
| 1-10 | 83% | 15% |
| 11-30 | 75% | 8% |
| 31-60 | 74% | 1.5% |
| 61-90 | 64% | 4% |

- **Most lateness fixes itself.** 3 of 4 accounts in 11-60 are gone within a month. The agent's default for low-balance, first-time 1-30 should be a light touch: an automated reminder, no human time.
- **Partial payment is the norm for accounts that stay.** Of accounts still listed after 4 weeks, 90% had made a payment in that time (20,798 vs 2,210). "Still on the list and **no payment** in 4 weeks" is the small, sharp group that needs a human. That is the escalation trigger, not DPD alone.
- **The second episode is the warning sign.**

  | Episode on the list | Reached 61+ DPD |
  |---|---|
  | 1st | 1.6% |
  | 2nd | 4.2% |
  | 3rd-5th | 2.5% |
  | 6th+ | 1.5% |

  Habitual late payers (6+ episodes) are slow but they pay. A customer late for the second time is 2.6× riskier than a first-timer. A risk score should weight "2nd episode" up and "chronic but always pays" down.
- **Segment matters less than behaviour.**
  - Reached 61+ per episode ranges from about 0.8% (government, schools) to 3.2% (retail).
  - Apartments and residential sit around 2.7-2.8%.
  - Segment adjusts the priors only; payment behaviour drives the actions.
- **Write-offs:** 669 accounts were last seen at 90+ DPD, holding about $2.06M. That is the loss the earlier signals above should shrink.

## 4. Merge point: customer-support email corpus

A separate pipeline is converting ~10 years of masked operations emails
into customer-support knowledge. To merge later without rework:
- Use the **same code vocabulary** (action + reason) to label support
  emails, so a billing question or dispute in support and in collections
  is the same event type.
- Share one **customer/premise key** (tenant + ESIID, with billing-system
  customer id as alias) and one **interaction event** shape: timestamp,
  channel, direction, party, reason code, FUDT, summary, source.
- Inbound classification (layer 3) and support triage should be one model
  / one prompt set with shared examples.

## 5. Build order

1. Fix importer (track from mapped column / CATEGORY, normalized values,
   stage fallback) and ESIID mapping; reset local data; wipe SQL for live
   run by hand. *(on hold until approved)*
2. Layer 1: profiler + mapping proposal + fingerprint + drift + dry run +
   snapshots. Test against real AR file and synthetic variants.
3. Code set + FUDT engine; record codes on every timeline event; desk view
   “due today / missing code or FUDT”.
4. Hard compliance rules incl. DNP gate (current DNP flow lacks it).
5. Email agent + inbound classifier with approval. Built for pasted demo emails (see
   "Reading replies"); no mailbox is connected.
6. Baselines from historical notes; experiments.
7. Voice. Browser test call built (see "Test call"); real phone calls are not.

## 6. Open questions

- Which REP / market rules apply first (Texas commercial only?
  residential later → different PUC rules).
- Are customers commercial only (company name present on ~99% of AR rows)?
- Payment data source: does the weekly AR file suffice, or is there a
  payments export?
- How CATEGORY was set — by CSR judgement only, or rules?

## Customer service agent above this one (proposal, not built)

Basis: 10,355 past customer emails (2018-2022), checked on a local machine. Topics were tagged earlier by an
AI: other 34%, payment 28%, billing 18%, cancellation 10%, pricing 6%, collections 4%. About 8% (827) touch
past-due matters. The reading accuracy of the production model on real emails has NOT been measured: the local
model (llama3.2:3b) was too weak (29 of 60 topics right) and real emails are not sent to a cloud AI.

- The customer service agent receives every message, finds the customer and the need, and keeps one history.
- It handles invoice copies, payment status, autopay and contact forms, cancellation and move-out requests.
- Past-due matters go to the collections agent, which decides by its own rules. Customer service cannot give
  extra time, waive a fee, change a promise or stop a DNP step.
- One email can need both: each agent does its part and the customer gets one answer.
- People get: legal, regulator (PUC, BBB, attorney general), no power now, hardship, fee waivers. Rates and
  renewals go to Sales; commission goes to the broker team.
- Attachments need their own step: about 1 email in 5 refers to one. Card numbers in emails are removed on arrival.

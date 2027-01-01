# Portfolio agent: plan

Written 2026-12-31. **Step 1 approved 2026-12-31; the other steps are not approved yet.** Local only until you say otherwise.

## What it is

One agent for the Portfolio module. It does four things:

1. Answers questions about the portfolio from the system's own figures.
2. Shows each day what needs a person: deals, position, settlement.
3. Follows a rulebook that you teach and a manager approves.
4. Reads deals and prepares them for Hedging and DAM. **This part exists already** (Deal Entry).

## What it never does

- Make up, estimate or work out a number itself. Every number comes from the same code the screens use.
- Buy, sell, or put a deal in Hedging or DAM without a person's approval.
- Change a formula, a price or a supplier term.
- Touch the pricing engine or another module.
- Forecast the DAM/RTM gap.

## Step 1: Questions

A question box on the agent's page. Example:

> **What were losses in July?**
> Total losses for July 2021 were 3,535.65 MWh, 6.18% of net metered load. This includes 45.83 MWh of UFE.
> From: ERCOT initial run, 31 of 31 days.

- It starts with the settlement: load, losses, UFE, excess, deficiency, resettlement, shared charges, prices, blocks,
  day-ahead trades, average buying rate, and any other figure on the Formulas page.
- Every answer names the month, the ERCOT run and how many days are loaded, and links to the screen.
- If no run is named, it uses the latest one loaded. If no year is named, it uses the latest such month loaded, and says so.
- If something is missing, it says what is missing. It never answers with a partial figure as if it were complete.
- If a word can mean two things, the other words decide. With no clue, it asks one short question with buttons.
  "Losses" with MWh, load or line is energy; with money, profit or deals it is profit or loss; alone, it asks.
  The same goes for "price" (real-time or our buying rate) and "load" (before or after losses).
- "And losses?" is read together with the question before it.
- An answer always gives the full name and the unit: "Total losses (energy): 3,535.65 MWh".
- What the system does not have, it says it does not have. It never gives a different figure in its place. Monthly
  profit or loss is one of these today.
- The AI only works out which figure and month you mean. It gets your question and the list of figure names, not the
  numbers. The system then fills in the numbers.

Meanings fixed from the start:

| Words | Always means |
|---|---|
| Average buying rate | All-in: deals, sleeve fees, resettlement, shared charges, fees and losses, per MWh of load before losses |
| Net metered load | Load before losses and UFE |
| Energy losses | Distribution and transmission losses and UFE, with the UFE part named |

Settlement answers take about 15 seconds today, because the month is worked out fresh each time.

## Step 2: Today page

A list like the billing and payment agents have. Each line has a count, a reason and a link.

| Area | What it shows |
|---|---|
| Deals | Deal loads waiting for approval; deals with no sleeve fee; deals with no price |
| Position | Tomorrow, next 7 days, next 30 days: forecast load against deals, and how much is short or long |
| Settlement | Days missing in a month; a newer ERCOT run loaded; a charge that could not be worked out; supplier terms missing for the month |
| MTM | No market prices for the day; MTM not run since the last deal change |

It only reads. Opening the page changes nothing.

## Step 3: Rulebook

It works like the other agents' rulebooks: you type a rule in plain words, the agent says how it understood it, and a
manager approves it. Old rules are kept, never deleted.

- First settings: how short or long the position may be before it is shown (day, week, month), and how many days a deal
  load may wait.
- The meanings in step 1 are in it from the start, and you can add your own words for a figure.
- The "never does" list above is locked; no rule can switch it off.

## Step 4: Oversight

The agent joins the Agent Oversight screen for logins that have the Portfolio module. Managers see its waiting work
there. Each question is logged with who asked, what was answered and from which run.

## The agent on top

Each module has its own agent, and one agent on top sends a question to the agent that has the figures. So the
questions part is one function that takes a question and gives back the answer, the figures and where they came from.
The page uses it now; the top agent can use the same one later. The top agent itself is not part of this plan.

## Later, each with its own yes

- Questions about position, MTM and prices.
- DAM/RTM gap view, then capacity prices and RTM adders.
- A morning run that prepares the Today list and records that it ran.
- Deal Entry reading the `.xls` DAM template.

## Database

- Step 1: one new table for the questions and answers.
- Step 3: one new table for the rules.
- Each is a new numbered migration, run on the local database first.

## What limits it today

- Settlement has July 2021 only, initial run only.
- `market_prices` has one row in the local database, so the MTM lines will show as missing prices.
- DAM purchases are for July 2021 only, so the position for coming days shows only what is in Hedging.

## For you to decide

1. **Order.** I suggest questions first, because the settlement figures are ready. The Today page can go first instead.
2. **Position limits.** The Risk screen turns yellow at 10% short for tomorrow and 20% for the week and month, and red
   at 20% and 30%. Should the agent start with those, or with yours? Needed only at step 3.

# Billing — gaps to fill

The list of what the billing engine needs from other modules, and what is
left in the engine. Written 2026-12-22, while building engine steps 1–3
(account ledger, cancel/rebill bucket, due days + late fee). The engine itself
is in `docs/BILLING_ENGINE.md`; migrations 077–083 are local only (see
`docs/DB_MIGRATIONS.md`).

Rule the engine follows: **bills only pick up what has been posted to the
account in the period.** Payments, adjustments and fees are made and posted
elsewhere.

## 1. Payment & adjustment module (not started)

Bills and payments/adjustments post and unpost separately (decided
2026-12-22). Unposting a bill leaves its payments, adjustments and late fees
posted.

| # | Gap | What exists today |
|---|-----|-------------------|
| P1 | **Unpost → change → post again** for a payment or adjustment. | A posted ledger row can't be changed. It can only be corrected by a new row (`correct_entry`). Pending rows can be edited or voided. |
| P2 | **Daily payment posting by cron**, the same way bills are posted. | Payments are copied into the ledger (`sync_payments`) only when a bill is posted or the late-fee run runs. |
| P3 | **Payment statuses REVERSED and UNDER_REVIEW**: what should each one do to the account? | Both are left out of the ledger and only counted. |
| P4 | **Master account payments**: how one payment of the master total is split across the sub meters. | Nothing splits it. Each meter has its own ledger. |
| P5 | **Bank payment and bounce files**: the format and how they are loaded. | You still need to find a way to share them. |
| P6 | **Phone payments** (iSigma used to take these). | None. |
| P7 | **One-time fees**: returned payment, disconnect and reconnect, and fees a REP creates themself (a fee catalog). | None. Recurring per-contract charges exist (`addon_charge_types`). |
| P8 | **Credits** from users, agents and bank files. | `add_adjustment` (manual) exists. No bank-file loader, and no agent path. |
| P9 | **Cancel/rebill items sent "to adjustment"** need to become adjustments. | The bucket stores the old and new 810 charge totals, and shows `adjustment_amount` = new − old (iSigma's "Posted Amount"). 867 usage items carry kWh only, with no dollar amount: how should a usage change be priced? |
| P10 | **Late fees owned here**: waive, unpost or change a late fee. | The daily run (`run_billing_daily.py`) creates the fees as `late_fee` ledger rows. Nothing can waive one. |
| P11 | **Map the iSigma adjustment file** fields into the ledger. The fields include a manual-or-system code (1000 = manual, 0 = system) and the log fields. | The ledger has `entry_source` manual/system, `entered_by` and `modified_by`. The mapping is not done. |
| P12 | **Tax on adjustments**: when does an adjustment carry tax? | The ledger has a `tax_amount` column. No rule yet. |
| P13 | **Deposits with interest**: which module owns them, how interest is calculated, and when it is paid or applied. The bill needs a separate deposit section. | A legacy `deposit` table exists (0 rows). There is no interest logic. |
| P14 | **Every payment, adjustment, transfer and collection goes to the home it belongs to** (user, 2026-12-23): to the active home while the ESI ID is active; once the account is closed, everything goes to the closed (inactive) home; when the ESI ID is going final and active at once, it goes to the home of the bill it belongs to. | `account_for_esi` finds only an active or going-final home. With none (closed account) or two, adjustments, transfers and opening balances land on an entry with no customer ID unless the caller gives one; payments fall back to the payment's own account number. The closed home and the per-bill choice are not built. |

## 2. Enrollment module

| # | Gap | What exists today |
|---|-----|-------------------|
| E1 | At enrollment, assign the customer ID and create a default contract and a new contract, whatever the status (active or pending). | This only happens at Mark Active, and the default contract has no `cust_id`. Billing, payments and adjustments now take the customer ID from the ESI's active enrollment (`enrollment_masterroll.customer_id`, status active or going_final), not from a contract (user, 2026-12-23). Enrolling an ESI ID makes a home for it; the customer ID names that home, and contracts, bills, payments and adjustments all sit under it. Customer ID is used only by the REP; TDSP/ERCOT/REP use the ESI ID. When the ESI ID goes inactive the account closes with its customer ID; enrolling it again gives a new customer ID (user, 2026-12-23). A bill for an ESI without a home is held as `no_customer_id`; more than one home at once is held as `esi_has_two_active_customer_ids` (both revert only). Enrollment must never allow two **active** homes, or two **going final** homes, on one ESI ID. |
| E2 | Fill each contract's **due days** and **late fee %** at enrollment. | The columns exist (081). Blank means the company default: 16 days / 5%. |
| E3 | Capture `premise_county` and the `*_tax_exempt` flags for a new customer. | These come from a one-time backfill only (`BILLING_ENGINE.md` §5.1). |
| E4 | Bundled or non-bundled product on the contract. | Not built. All billing assumes non-bundled (`BILLING_ENGINE.md` §5.2). |
| E5 | Link each **Sub** contract to its master at enrollment (`contract_renewal.master_customer_id` = the master's customer number). | The master bill finds subs by `master_customer_id` (or `bill_to_id`). In local dev, 0 of the 4,588 Sub contracts have either filled, so no master bill can be built from today's data. |
| E6 | Never leave two **active** contracts on one ESI ID covering the same days. Billing rule (user, 2026-12-23): the energy charge uses every contract that covers the service period, split by days (2, 3 or more, the switch day going to the new contract); everything else uses the most recent contract. | When two active contracts cover the same days, energy is charged once per contract. The bill is held with the exception `contracts_cover_same_days`, which cannot be approved: fix the contracts, revert the bill, bill again. The default contract (`account_type='default'`) is the fallback and bills only days no other active contract covers. A period with days that no contract covers (not even the default) is flagged `contract_coverage_gap`, highlighted on Ready to Bill as an enrollment issue. |
| E7 | **Going final + active on one ESI ID** (move-out or switch). This is valid (user, 2026-12-23): the old home is going final and the new home is active. ERCOT sends the move-out / switch transaction before the billing and usage transactions, so the system expects a final bill. Each EDI goes to the home its billing period belongs to: the final usage goes to the going-final home, everything after goes to the active home. The final bill's 867 has purpose `ORIGINAL_FINAL` for that ESI ID. Enrollment needs to: (a) set the old enrollment to `going_final` when the move-out / switch transaction arrives; (b) store the date the old home ends and the new home starts, so billing can find the right home and whom to bill; (c) close the old home after its final bill. | Nothing in the code sets an enrollment to `going_final`, and no move-out / switch date is stored. The 867 purpose (`ORIGINAL_FINAL` included) is already read and stored on each usage row. Billing today takes every `active` or `going_final` enrollment as a home, so going final + active on one ESI ID is held as `esi_has_two_active_customer_ids` until enrollment provides the split. |
| E8 | **Load an existing customer book into enrollment homes.** A new REP (or a reload) arrives with customers already enrolled: each ESI ID needs its home (`enrollment_masterroll` row, status active, customer ID) without going through the enrollment batch flow. | The only code that creates a home is enrollment batch generation (`routers/enrollment_engine.py`). The contract spreadsheet upload (`POST /api/contract-renewal/upload`) writes `cust_id` onto contracts only, so a reupload does not create homes. Live on 2026-12-23: 10,792 active contracts, 0 with a customer ID; its one enrollment batch shows 0 homes. |

## 3. Left in the billing engine

| # | Gap | Notes |
|---|-----|-------|
| B1 | **Bill PDF**: single and master. | Built locally. Single: `GET /api/billing-engine/invoices/{id}/pdf`. Master: `GET /api/billing-engine/invoices/{master meter invoice id}/master-pdf`, in the old order: summary page with one payment stub, the master's meter bill, a charge summary (one row per meter, then a total), then each sub's bill. It refuses (409) if any sub has no bill with the same bill date. Open: whether sub bills inside a master bill should have their own stubs (the old ones did not). Bill number: the master bill, its summary page and the master meter bill all use the master meter's own bill number, no suffix (user, 2026-12-22); download file name: `customerid_billnumber_M_yyyymmdd.pdf` for a master bill, `customerid_billnumber_yyyymmdd.pdf` for a single bill (user, 2026-12-22). Charge Summary "Other" column = monthly charge, plus any other recurring charges the contract sets (user, 2026-12-22). Due date: a sub on a master gets the master contract's due days; once taken off the master (link cleared) it uses its own. The master bill refuses (409) if a sub bill has another due date (user, 2026-12-22). Late fee % still comes from each meter's own contract (not asked). |
| B7 | **Wording for the notice on every bill.** | Built like the old bill. The disconnection warning and the PUC complaint text default to the old bill's wording; `TENANT_BILL_DISCONNECT_NOTICE` / `TENANT_BILL_COMPLAINT_NOTICE` replace them. "Manage your account at" uses the tenant website. The donation line (`TENANT_BILL_DONATION_NOTE`) and extra text (`TENANT_BILL_NOTICE`) are blank by default. Open: the PUC address and phones are copied from the old bill and were not checked against puc.texas.gov (the site blocked the check). |
| B8 | **Utility outage phone numbers.** | Done locally: `tdsp_contacts` (082, collation fix 083) has CenterPoint, Oncor, AEP Texas Central and North, and TNMP, looked up by the 867's DUNS. Sharyland and other utilities are not in it yet; for those, the bill prints the utility name without a phone. |
| B9 | **"Amount due after the due date"** on the stub. | Worked out as amount due + late fee % × (amount due − late fees already on the account), the same base the late-fee run uses. Is this right? |
| B10 | **Bill exceptions that hold a bill** (user, 2026-12-22: approve, or revert and fix). | Built locally (`controllers/bill_exceptions.py`). First one: `sub_due_days_differ_from_master`, raised when a bill is made for a sub on a master whose own contract due days differ from the master's (the bill still uses the master's due date). Posting refuses a bill with an open one, and bulk post skips it with the reason. Approve: `POST /api/billing-engine/invoices/{id}/approve-exception` or `/invoices/bulk-approve-exception` (`flag`, optional `note`), logged in `user_log`. Revert clears it; the check runs again when the bill is made again. Screen built on Billing → Invoices: an Exceptions column, an "Open exceptions only" filter, an Approve button per bill, and "Approve Exceptions (N)" for selected bills, with an optional note. Approve buttons show only for admins and draft bills. Checked in the browser on local test bills, which were deleted afterwards. Not yet: a fuller review screen (B3). |
| B2 | **Mark printed / mailed / emailed**, then email sending and the print batch. | The invoice has `sent_at`. There is no mailed or emailed split. |
| B3 | **Review screen** for the day's bills: exceptions, mass revert, mass post. | The single and mass actions exist in the API. A full flagged-period queue doesn't (`BILLING_ENGINE.md` §5.6). |
| B4 | **EDI inbox per REP** (a new REP's files arriving on their own). | Files are uploaded by hand today. |
| B5 | **Daily billing job on the server** (`ecosystem.billing.config.js`). | Written, but not set up on the VPS. |
| B6 | What iSigma's Queue Status **`P`** meant (all 83 rows in the 2018 list). | Unknown. Maybe "processed". |

## 4. Before any of this goes live

- Migrations 077 to 083 are on local dev only.
- Nothing from steps 1–3 is committed.

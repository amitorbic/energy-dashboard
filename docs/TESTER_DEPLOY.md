# Collections agent: putting the tester version live

You run every step here by hand. Nothing in the app deploys itself, emails a
customer, or phones anyone: letters stop in the Outbox and calls happen in the
browser.

## What testers get

- A login that only opens **Past Due**. The server refuses everything else, not just the menu.
- 31 made-up accounts (`DEMO-001` to `DEMO-031`). If any other collections account or AR sheet is loaded, tester logins are shut out until it is removed.
- They act as a manager inside Past Due: they can approve late promises and release letters. They cannot switch a letter to automatic, import a sheet or add an account.
- Daily limits for each person and for everyone together, because calls and replies cost OpenAI and Cartesia credit.

## 1. On your PC: get the branch to the server's branch

The server deploys `master`.

```bash
git push origin collections-agent-testers
git checkout master
git merge --ff-only collections-agent-testers
git push origin master
```

## 2. On the server: back up, then get the files

```bash
ssh <your-vps-alias>
cd /var/www/energyapp
git rev-parse HEAD        # write this down: it is the version to go back to
mysqldump --single-transaction -u <db_user> -p energyapp > ~/energyapp-before-testers.sql
ls -lh ~/energyapp-before-testers.sql   # must not be empty
git fetch origin && git merge --ff-only origin/master
```

Do not restart anything yet: the new code needs the new tables.

## 3. Migrations 059 to 068

First check for the column from migration 045. One row means it is there. If
nothing comes back, run `045_add_must_change_password_to_users.sql` first.

```bash
mysql -u <db_user> -p energyapp -e "SHOW COLUMNS FROM users LIKE 'must_change_password'"
```

Then run these one at a time, in this order. **067 comes before 061**: it puts
back table keys that live lost in an old import, and 061 fails without them.
**If one shows an error, stop there.**

```bash
mysql -u <db_user> -p energyapp < api/migrations/059_collections_account_key_index.sql
mysql -u <db_user> -p energyapp < api/migrations/060_create_collections_ar_snapshots.sql
mysql -u <db_user> -p energyapp < api/migrations/067_restore_collections_keys.sql
mysql -u <db_user> -p energyapp < api/migrations/061_create_collections_next_actions.sql
mysql -u <db_user> -p energyapp < api/migrations/062_create_collections_outbox.sql
mysql -u <db_user> -p energyapp < api/migrations/063_create_collections_agent_runs.sql
mysql -u <db_user> -p energyapp < api/migrations/064_create_collections_calls.sql
mysql -u <db_user> -p energyapp < api/migrations/065_add_collections_account_language.sql
mysql -u <db_user> -p energyapp < api/migrations/066_create_collections_replies.sql
mysql -u <db_user> -p energyapp < api/migrations/068_restore_reporting_views.sql
```

If 061 was already tried and failed with "Missing index for constraint", its
first half is in place. Do not run the whole file again. Run 067, then only its
second half, then go on with 062:

```bash
sed -n '/^CREATE TABLE/,$p' api/migrations/061_create_collections_next_actions.sql | mysql -u <db_user> -p energyapp
```

The other migrations listed as pending in `DB_MIGRATIONS.md` are not needed for this.

## 4. Settings in `/var/www/energyapp/api/.env`

| Name | Needed? | What it is |
|---|---|---|
| `SECRET_KEY` | **Must be set** | Signs the logins. If it is missing, the app uses a value that is in the source code, and anyone who has seen it can make a login. Use a long random value. Changing it logs everyone out once. |
| `OPENAI_API_KEY` | Must be set | The agent's listening and thinking |
| `CARTESIA_API_KEY` | Must be set | Siya's voice, used only when the tester picks Siya. If the key is missing, the practice voice (OpenAI) speaks. If the credit runs out, Siya's calls go on as text only. |
| `COLLECTIONS_COMPANY_NAME`, `_PHONE`, `_TOLL_FREE`, `_EMAIL`, `_WEBSITE`, `_PAY_ADDRESS`, `_LEGAL_ADDRESS` | Yes | Printed in the letters. Copy the test values from your PC's `.env`; a letter with a missing value cannot be released. If the name or website is missing, the portal's own (`TENANT_DISPLAY_NAME`, `TENANT_WEBSITE`) is used. |
| `COLLECTIONS_CALLS_PER_DAY` | Optional | `30,100` = 30 calls for each person, 100 for everyone, in 24 hours |
| `COLLECTIONS_REPLIES_PER_DAY` | Optional | `50,200`, same idea |
| `API_DOCS` | **Leave it out** | `on` opens the API map (`/docs`, `/openapi.json`), which lists every address of the API. For your own PC only; on the server it stays off. |

Also set a monthly spending limit in the OpenAI and Cartesia accounts. That is
the only hard stop on cost.

Check the web server (nginx) settings:

- The site is on **HTTPS**. Browsers block the microphone otherwise.
- `client_max_body_size` is at least `5m`. The usual 1 MB cuts off a caller who speaks for more than about 20 seconds.

## 5. Build and restart

```bash
cd /var/www/energyapp/app
npm ci
npm run build
pm2 restart energyapp-api energyapp-frontend
pm2 logs energyapp-api --lines 30 --nostream
```

## 6. Load the demo accounts

`--clear-others` **permanently deletes** every collections account that is not
demo, with its history, and every AR sheet. Live holds only test data today; do
not use this once real accounts are loaded.

Use the same Python that `energyapp-api` runs on (if it has a virtual environment, activate it first).

```bash
cd /var/www/energyapp/api
python3 -m scripts.load_collections_demo --server --clear-others
```

It asks you to type the database name. The last line should be
`31 demo accounts loaded ... 0 on an unexpected step.`

## 7. The agent's daily run

```bash
pm2 start ecosystem.collections.config.js
pm2 save
```

## 8. Create the testers

One login for each person, so the limits and their results stay separate.

```bash
python3 -m scripts.create_tester add "Their Name" them@company.com             # works for 14 days
python3 -m scripts.create_tester add "Their Name" them@company.com --days 7    # 1 to 90 days
python3 -m scripts.create_tester list                                          # with each end date
python3 -m scripts.create_tester extend them@company.com --days 14             # more days, from today
python3 -m scripts.create_tester reset them@company.com    # forgot the password
python3 -m scripts.create_tester remove them@company.com   # stops working at once
```

A login works through its last day and then stops by itself; the tester is told it
has ended. The password is shown once. Send it to the tester yourself; they choose their
own at the first login. Send them `docs/TESTER_GUIDE.md` too.

## 9. Check before you send the logins

Create a tester for yourself, then:

- [ ] After choosing a password you land on Past Due > Today, with 31 accounts across its tabs.
- [ ] The left menu shows only Past Due. Opening `/portfolio` brings you back.
- [ ] One test call on your phone or laptop: pick the voice "Siya"; you hear her and she hears you.
- [ ] One pasted reply is read and a letter appears in the Outbox.
- [ ] Your own admin login still opens everything, including the chat assistant.
- [ ] `https://<your-site>/api/docs` and `/api/openapi.json` show "Not Found".

## Updating a server that already has the tester version

For the 2026-12-21 update (practice page, Rulebook, 2020 inactive timeline, letter wording,
American voice, background noise, no model names, tester end dates, API map off).

```bash
ssh <your-vps-alias>
cd /var/www/energyapp
git rev-parse HEAD        # write this down: it is the version to go back to
mysqldump --single-transaction -u <db_user> -p energyapp > ~/energyapp-before-rulebook.sql
ls -lh ~/energyapp-before-rulebook.sql   # must not be empty
git fetch origin && git merge --ff-only origin/master
mysql -u <db_user> -p energyapp < api/migrations/073_replies_stop_emails.sql
mysql -u <db_user> -p energyapp < api/migrations/074_ar_snapshot_adjustments.sql
mysql -u <db_user> -p energyapp < api/migrations/075_collections_rulebook.sql
mysql -u <db_user> -p energyapp < api/migrations/076_tester_access_until.sql
grep -n "^API_DOCS" api/.env    # must print nothing
cd app && npm ci && npm run build && cd ..
pm2 restart energyapp-api energyapp-frontend
pm2 logs energyapp-api --lines 30 --nostream
cd api && python3 -m scripts.load_collections_demo --server
```

If a migration shows an error, stop there. The last line of the demo load should end
`0 on an unexpected step.` The Rulebook starts empty on the server: the rules taught on a
PC stay in that PC's database. Without a local model on the server, the Rulebook and email
replies use OpenAI. Testers who already exist get 14 days from the day 076 runs; give
more with `extend`.

## Every week while testing

Reload the demo. Days late count from the day it was loaded, and the agent
stops writing letters once the data is more than 8 days old.

```bash
cd /var/www/energyapp/api && python3 -m scripts.load_collections_demo --server
```

What testers said and what the agent did is first saved to
`api/demo_results/results_<date>.json`. Keep those files: they are the test results.

## Going back

The new tables and columns can stay; the old code ignores them.

```bash
cd /var/www/energyapp
git reset --hard <the version you wrote down>
cd app && npm ci && npm run build
pm2 delete collections-daily
pm2 restart energyapp-api energyapp-frontend
```

Remove the testers **before** going back: the older code does not know the
tester role and would not limit those logins to Past Due.
Accounts deleted in step 6 only come back from the backup.

# Portfolio engine: pilot checklist

Steps that only you can do (they need the VPS, your PC with VPN, or a
purchase). Tick them off as you go.

## Before sharing with the pilot company

- [ ] Deploy latest `master` on the VPS (`git fetch origin && git merge --ff-only origin/master`, never plain `git pull`), rebuild the frontend, `pm2 restart energyapp-api energyapp-frontend`.
- [ ] Migrations 057 and 058 applied on the pilot company's database (see `docs/DB_MIGRATIONS.md`).
- [ ] Pilot company's settled load history loaded, then run `refresh_company_shape` on the VPS. Open the Position screen and check the Load (Forecast) row looks like their business (not another company's).
- [ ] Fill `VPS_SSH=` in `C:\Users\Amit\energyapp-vps.env`, run `python C:\AmeriPower\api\run_daily_pulls.py --check`, then one full run and read `C:\Users\Amit\energyapp-pulls.log`.
- [ ] Register the daily scheduled task (19:30 IST). Without it the forecast data goes stale after about 7 days.
- [ ] Log in to live as a pilot-style user and open Position (Daily, Hourly, Hour Blocks) once.

## Before a second customer

- [ ] Fix the VPS reference-data sync login ("Access denied"): check the DB user/password in the VPS `.env` and `MASTER_DB_NAME=ameripower_master`.
- [ ] Buy the IPRoyal proxy so the VPS can pull ERCOT itself; until then the PC pull is the only source.
- [ ] Price and weather scrapers are blocked on live (same ERCOT IP block); they need the proxy too.
- [ ] `pm2 delete ercot-lfc-scraper` (obsolete) and check `pm2 logs reference-data-reconcile`.

## Known limits to tell the pilot company

- Forecast range (Min/Max/Bands) held actual load in about 56% of hours: it is a guide, not a guarantee.
- The assistant's "ERCOT forecast" answer is a monthly historical pattern, not an hourly forecast; hourly and daily forecasts are on the Position screen.

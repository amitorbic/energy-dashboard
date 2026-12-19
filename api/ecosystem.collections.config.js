module.exports = {
  apps: [
    {
      name: "collections-daily",
      script: "run_collections_daily.py",
      interpreter: "python3",
      cwd: "/var/www/energyapp/api",
      // Every day 7:00 AM Central in summer (CDT, UTC-5), 6:00 AM in winter:
      // VPS cron runs in UTC and does not follow DST. Needs migrations 059-066.
      cron_restart: "0 12 * * *",
      autorestart: false,
      watch: false,
      env: {
        PYTHONPATH: "/var/www/energyapp/api",
      },
    },
  ],
};

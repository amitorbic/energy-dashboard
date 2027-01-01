module.exports = {
  apps: [
    {
      name: "payments-daily",
      script: "run_payments_daily.py",
      interpreter: "python3",
      cwd: "/var/www/energyapp/api",
      // Every day 6:00 AM Central in summer (CDT, UTC-5), 5:00 AM in winter:
      // VPS cron runs in UTC and does not follow DST. Before billing-daily (late
      // fees, 11:30) and collections-daily (12:00), so both see the payments.
      // Needs migrations 094 and 095.
      cron_restart: "0 11 * * *",
      autorestart: false,
      watch: false,
      env: {
        PYTHONPATH: "/var/www/energyapp/api",
      },
    },
  ],
};

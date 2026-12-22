module.exports = {
  apps: [
    {
      name: "billing-daily",
      script: "run_billing_daily.py",
      interpreter: "python3",
      cwd: "/var/www/energyapp/api",
      // Every day 6:30 AM Central in summer (CDT, UTC-5), 5:30 AM in winter:
      // VPS cron runs in UTC and does not follow DST. Needs migrations 077-081.
      cron_restart: "30 11 * * *",
      autorestart: false,
      watch: false,
      env: {
        PYTHONPATH: "/var/www/energyapp/api",
      },
    },
  ],
};

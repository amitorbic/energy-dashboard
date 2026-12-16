module.exports = {
  apps: [
    {
      // NP3-561-CD into ercot_lfc_history; replaces ercot-lfc-scraper (which
      // needed a paid proxy). Also copies it to tenant databases.
      name: "ercot-weather-forecast-pull",
      script: "pull_ercot_weather_forecast.py",
      interpreter: "python3",
      cwd: "/var/www/energyapp/api",
      cron_restart: "40 6,12,16,20 * * *",
      autorestart: false,
      watch: false,
      env: {
        PYTHONPATH: "/var/www/energyapp/api",
      },
    },
    {
      name: "ercot-actuals-pull",
      script: "pull_ercot_actuals.py",
      interpreter: "python3",
      cwd: "/var/www/energyapp/api",
      // 1:30 AM CT, before the 2:00 AM reference-data-reconcile copies
      // ercot_load_history to tenant databases.
      cron_restart: "30 1 * * *",
      autorestart: false,
      watch: false,
      env: {
        PYTHONPATH: "/var/www/energyapp/api",
      },
    },
    {
      name: "ercot-model-forecast-pull",
      script: "pull_ercot_model_forecast.py",
      interpreter: "python3",
      cwd: "/var/www/energyapp/api",
      // 6:40 AM CT: takes the last posting before 7 AM.
      cron_restart: "40 6 * * *",
      autorestart: false,
      watch: false,
      env: {
        PYTHONPATH: "/var/www/energyapp/api",
      },
    },
    {
      // copies the 6:40 pull to tenant databases
      name: "ercot-model-forecast-sync",
      script: "scripts/sync_reference_data.py",
      args: "--mode incremental --table ercot_lfc_model",
      interpreter: "python3",
      cwd: "/var/www/energyapp/api",
      cron_restart: "50 6 * * *",
      autorestart: false,
      watch: false,
      env: {
        PYTHONPATH: "/var/www/energyapp/api",
      },
    },
    {
      name: "company-shape-refresh",
      script: "refresh_company_shape.py",
      args: "--all-tenants",
      interpreter: "python3",
      cwd: "/var/www/energyapp/api",
      // 3:00 AM CT, after the reconcile and well before the 7 AM forecast.
      cron_restart: "0 3 * * *",
      autorestart: false,
      watch: false,
      env: {
        PYTHONPATH: "/var/www/energyapp/api",
      },
    },
  ],
};

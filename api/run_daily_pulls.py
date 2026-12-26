"""
Daily ERCOT pulls from this PC into the live database, for as long as the live server
cannot reach ERCOT itself (its IP is blocked and the proxy subscription is not renewed).

What it does, in order:
  1. Checks the VPN adapter is up (ERCOT must be reachable from this PC). If not, it stops.
  2. Opens an SSH tunnel to the live server's MySQL (unless one is already open).
  3. Runs pull_ercot_weather_forecast.py, pull_ercot_actuals.py, pull_ercot_model_forecast.py
     and pull_ercot_prices.py.
  4. Closes the tunnel it opened. Writes everything to a log file.

Settings live OUTSIDE the project, in the file named by --vps-env (default
C:\\Users\\Amit\\energyapp-vps.env, never committed):
    DB_HOST=127.0.0.1  DB_PORT=13306  DB_USER=...  DB_PASSWORD=...  DB_NAME=energyapp
    VPS_SSH=root@<server address>      (key login: the PC must reach it without a password)
    VPN_ADAPTER=ProtonVPN              (name of the VPN adapter in Windows network connections)
ERCOT sign-in details come from api/.env next to this script. Nothing secret is logged.

    python run_daily_pulls.py            # the real run
    python run_daily_pulls.py --check    # only checks VPN, settings and server reachability
"""
import argparse
import datetime as dt
import os
import socket
import subprocess
import sys
import time

from dotenv import dotenv_values

API_DIR = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser("~")
DEFAULT_VPS_ENV = os.path.join(HOME, "energyapp-vps.env")
DEFAULT_LOG = os.path.join(HOME, "energyapp-pulls.log")
TUNNEL_PORT = 13306
# script, per-script time limit in seconds (actuals may have a backlog to catch up)
PULLS = [
    ("pull_ercot_weather_forecast.py", 30 * 60),
    ("pull_ercot_actuals.py", 3 * 3600),
    ("pull_ercot_model_forecast.py", 30 * 60),
    ("pull_ercot_prices.py", 30 * 60),
]


class Log:
    def __init__(self, path):
        self.path = path

    def __call__(self, message=""):
        line = f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  {message}"
        print(line, flush=True)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def vpn_is_up(adapter: str) -> bool:
    """True when the Windows network adapter with this name exists and is Up."""
    command = f"(Get-NetAdapter -Name '{adapter}' -ErrorAction SilentlyContinue).Status"
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", command],
                             capture_output=True, text=True, timeout=60).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    return out.strip() == "Up"


def port_open(host: str, port: int, timeout: float = 5.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def ssh_host_port(target: str) -> tuple[str, int]:
    """'root@1.2.3.4' -> ('1.2.3.4', 22); 'root@1.2.3.4:2222' is not ssh syntax, so port stays 22."""
    return target.rsplit("@", 1)[-1], 22


def build_env(vps_env: dict, api_env: dict) -> dict:
    """Environment for the pull scripts: ERCOT sign-in from api/.env, live database from the
    VPS file, and the expired proxy switched off."""
    env = dict(os.environ)
    env.update({k: v for k, v in api_env.items() if v is not None})
    env.update({k: v for k, v in vps_env.items() if v is not None})
    env["PROXY_USER"] = ""
    env["PROXY_PASS"] = ""
    return env


def problems(vps_env: dict, api_env: dict) -> list[str]:
    out = []
    for key in ("DB_USER", "DB_PASSWORD", "DB_NAME", "VPS_SSH"):
        if not vps_env.get(key):
            out.append(f"{key} is empty in the VPS settings file")
    if vps_env.get("DB_NAME") and vps_env["DB_NAME"] != "energyapp":
        out.append("DB_NAME in the VPS settings file is not energyapp")
    for key in ("ERCOT_USERNAME", "ERCOT_PASSWORD", "ERCOT_SUBSCRIPTION_KEY"):
        if not api_env.get(key):
            out.append(f"{key} is missing from api/.env")
    return out


def open_tunnel(target: str, log: Log):
    """Start the SSH tunnel; returns the process, or None if one is already open."""
    if port_open("127.0.0.1", TUNNEL_PORT, 1):
        log(f"port {TUNNEL_PORT} is already open - using the existing tunnel")
        return None
    proc = subprocess.Popen(
        ["ssh", "-N", "-L", f"{TUNNEL_PORT}:127.0.0.1:3306",
         "-o", "BatchMode=yes", "-o", "ExitOnForwardFailure=yes",
         "-o", "ServerAliveInterval=30", "-o", "ConnectTimeout=20", target],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    for _ in range(40):
        if proc.poll() is not None:
            log(f"ssh stopped: {(proc.stdout.read() or '').strip()[:300]}")
            raise SystemExit("could not open the SSH tunnel")
        if port_open("127.0.0.1", TUNNEL_PORT, 1):
            log("SSH tunnel is open")
            return proc
        time.sleep(1)
    proc.terminate()
    raise SystemExit("SSH tunnel did not open within 40 seconds")


def run_pull(script: str, limit: int, env: dict, log: Log) -> bool:
    log(f"running {script}")
    try:
        result = subprocess.run([sys.executable, os.path.join(API_DIR, script)], cwd=API_DIR,
                                env=env, capture_output=True, text=True, timeout=limit)
    except subprocess.TimeoutExpired:
        log(f"{script}: TIMED OUT after {limit // 60} minutes (run again; it continues where it stopped)")
        return False
    output = (result.stdout + result.stderr).strip().splitlines()
    for line in output[-15:]:
        log(f"    {line}")
    ok = result.returncode == 0
    log(f"{script}: {'done' if ok else f'FAILED (exit {result.returncode})'}")
    return ok


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vps-env", default=DEFAULT_VPS_ENV)
    ap.add_argument("--log", default=DEFAULT_LOG)
    ap.add_argument("--check", action="store_true", help="check only; change nothing")
    ap.add_argument("--wait-minutes", type=int, default=180,
                    help="if the VPN is off, keep checking every minute for this long before giving up")
    a = ap.parse_args()
    log = Log(a.log)

    if not os.path.exists(a.vps_env):
        log(f"STOPPED: settings file not found: {a.vps_env}")
        return 2
    vps_env = dotenv_values(a.vps_env)
    api_env = dotenv_values(os.path.join(API_DIR, ".env"))
    adapter = vps_env.get("VPN_ADAPTER") or "ProtonVPN"

    waited = 0
    while not vpn_is_up(adapter) and not a.check and waited < a.wait_minutes:
        if waited == 0:
            log(f"VPN adapter '{adapter}' is not up - waiting up to {a.wait_minutes} min for it")
        time.sleep(60)
        waited += 1
    if not vpn_is_up(adapter):
        log(f"STOPPED: VPN adapter '{adapter}' is not up - nothing was run")
        return 3
    log(f"VPN adapter '{adapter}' is up")

    issues = problems(vps_env, api_env)
    if issues:
        for issue in issues:
            log(f"STOPPED: {issue}")
        return 2
    host, port = ssh_host_port(vps_env["VPS_SSH"])
    if not port_open(host, port):
        log("STOPPED: the live server does not answer on the SSH port")
        return 4
    if a.check:
        log("check passed: VPN up, settings complete, server reachable. Nothing was run.")
        return 0

    env = build_env(vps_env, api_env)
    tunnel = open_tunnel(vps_env["VPS_SSH"], log)
    try:
        results = [run_pull(script, limit, env, log) for script, limit in PULLS]
    finally:
        if tunnel is not None:
            tunnel.terminate()
            log("SSH tunnel closed")
    if all(results):
        log("all pulls finished")
        return 0
    log("FINISHED WITH FAILURES - see above")
    return 1


if __name__ == "__main__":
    sys.exit(main())

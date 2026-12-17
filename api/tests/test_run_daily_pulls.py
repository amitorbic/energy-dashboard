import datetime as dt
import subprocess

import run_daily_pulls as r
from utils.ercot_api import central_today


GOOD_VPS = {"DB_USER": "u", "DB_PASSWORD": "p", "DB_NAME": "energyapp", "VPS_SSH": "root@203.0.113.5"}
GOOD_API = {"ERCOT_USERNAME": "a", "ERCOT_PASSWORD": "b", "ERCOT_SUBSCRIPTION_KEY": "c"}


def test_problems_none_when_complete():
    assert r.problems(GOOD_VPS, GOOD_API) == []


def test_problems_lists_each_gap():
    found = r.problems({**GOOD_VPS, "DB_PASSWORD": "", "VPS_SSH": None}, {"ERCOT_USERNAME": "a"})
    text = " ".join(found)
    assert "DB_PASSWORD" in text and "VPS_SSH" in text
    assert "ERCOT_PASSWORD" in text and "ERCOT_SUBSCRIPTION_KEY" in text


def test_problems_refuses_another_database():
    assert any("energyapp" in p for p in r.problems({**GOOD_VPS, "DB_NAME": "other"}, GOOD_API))


def test_env_uses_live_database_and_switches_proxy_off(monkeypatch):
    monkeypatch.setenv("PROXY_USER", "old")
    env = r.build_env({**GOOD_VPS, "DB_HOST": "127.0.0.1", "DB_PORT": "13306"},
                      {**GOOD_API, "DB_HOST": "local", "PROXY_USER": "expired", "PROXY_PASS": "x"})
    assert env["DB_HOST"] == "127.0.0.1" and env["DB_PORT"] == "13306"
    assert env["PROXY_USER"] == "" and env["PROXY_PASS"] == ""
    assert env["ERCOT_USERNAME"] == "a"


def test_vpn_up_only_when_adapter_reports_up(monkeypatch):
    def fake(out):
        return lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=out, stderr="")
    monkeypatch.setattr(r.subprocess, "run", fake("Up\r\n"))
    assert r.vpn_is_up("ProtonVPN")
    for out in ("", "Disconnected\r\n", "Down\r\n"):
        monkeypatch.setattr(r.subprocess, "run", fake(out))
        assert not r.vpn_is_up("ProtonVPN")


def test_vpn_missing_powershell_counts_as_down(monkeypatch):
    def boom(*a, **k):
        raise OSError
    monkeypatch.setattr(r.subprocess, "run", boom)
    assert not r.vpn_is_up("ProtonVPN")


def test_ssh_host():
    assert r.ssh_host_port("root@203.0.113.5") == ("203.0.113.5", 22)


def test_central_today_is_a_date_within_a_day_of_utc():
    delta = abs((central_today() - dt.datetime.now(dt.timezone.utc).date()).days)
    assert delta <= 1

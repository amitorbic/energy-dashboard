"""Forecast types built on the main forecast, and the by-model pull's parsing."""
import datetime as dt

import pytest

import pull_ercot_model_forecast as pm
from controllers import forecast_variants as fv

D = dt.date(2026, 12, 17)


def test_grid_keeps_totals_in_every_view():
    load = {"NORTH": [1.0] * 48}
    for view, columns in (("hourly", 48), ("fifteen_min", 192), ("daily", 2), ("monthly", 1)):
        labels, out = fv.grid(load, D, D + dt.timedelta(1), 1, 24, view)
        assert len(labels) == columns and sum(out["NORTH"]) == pytest.approx(48)


def test_grid_honours_partial_first_and_last_day():
    labels, out = fv.grid({"NORTH": list(range(48))}, D, D + dt.timedelta(1), 23, 2, "hourly")
    assert labels == ["12/17 HE23", "12/17 HE24", "12/18 HE01", "12/18 HE02"]
    assert out["NORTH"] == [22, 23, 24, 25]


def test_smooth_removes_a_spike_without_changing_a_flat_line():
    assert fv.smooth([4.0] * 5) == [4.0] * 5
    assert fv.smooth([0.0, 0.0, 8.0, 0.0, 0.0]) == [0.0, 2.0, 4.0, 2.0, 0.0]


def test_what_if_defaults_and_limits():
    pct, added = fv.parse_what_if(
        {"what_if": {"load_change_pct": "5", "added": [{"zone": "north", "annual_mwh": 1000}]}},
        D, D, ["NORTH"])
    assert pct == 5 and added == [("NORTH", 1000.0, D, D)]
    with pytest.raises(ValueError):
        fv.parse_what_if({"what_if": {"load_change_pct": -101}}, D, D, ["NORTH"])
    with pytest.raises(ValueError):
        fv.parse_what_if({"what_if": {"added": [{"zone": "X", "annual_mwh": 1}]}}, D, D, ["NORTH"])


def test_pull_takes_todays_last_posting_before_seven():
    docs = [("2026-12-17T06:30:00", 2), ("2026-12-17T05:30:00", 1), ("2026-12-17T07:30:00", 3)]
    assert pm.choose(docs, D) == ("2026-12-17T06:30:00", 2)
    assert pm.choose(docs, D + dt.timedelta(1)) == ("2026-12-17T07:30:00", 3)


def test_weather_forecast_pull_picks_and_parses():
    import pull_ercot_weather_forecast as pw

    docs = [("2026-12-16T05:30:00", 1), ("2026-12-16T06:30:00", 2), ("2026-12-16T09:30:00", 3),
            ("2026-12-17T08:30:00", 4)]
    assert pw.choose(docs, False) == [docs[-1]]
    assert pw.choose(docs, True) == [docs[1], docs[3]]
    row = {"deliverydate": "12/18/2026", "hourending": "24:00", "dstflag": "N", "systemtotal": "36"}
    row.update({k: "1" for k in ("coast", "east", "farwest", "north", "northcentral",
                                 "southcentral", "southern", "west")})
    assert pw.parse([row], docs[0][0]) == [
        ("2026-12-16", "05:30:00", dt.date(2026, 12, 18), 24, "N", *[1.0] * 8, 36.0)]


def test_api_requests_use_the_proxy_only_when_configured(monkeypatch):
    import urllib.request

    from utils import ercot_api

    def proxies():
        return [h.proxies for h in ercot_api.opener().handlers
                if isinstance(h, urllib.request.ProxyHandler) and "https" in h.proxies]

    for name in ("PROXY_USER", "PROXY_PASS", "PROXY_HOST", "PROXY_PORT", "HTTPS_PROXY", "https_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {})
    assert proxies() == []
    monkeypatch.setenv("PROXY_USER", "u")
    monkeypatch.setenv("PROXY_PASS", "p@ss")
    assert proxies() == [{"https": "http://u:p%40ss@geo.iproyal.com:12321"}]

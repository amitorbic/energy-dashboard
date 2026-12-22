import datetime as dt
import json

import pull_ercot_prices as prices


def rtm(hour, interval, kind="HU", price=1.0, dst=False):
    return {"deliveryDate": "2026-09-19", "deliveryHour": hour, "deliveryInterval": interval,
            "settlementPoint": "HB_NORTH", "settlementPointType": kind,
            "settlementPointPrice": price, "DSTFlag": dst}


def test_rtm_interval_ending_matches_the_stored_format():
    assert prices.rtm_row(rtm(1, 1))[1] == "00:15:00"
    assert prices.rtm_row(rtm(13, 4))[1] == "13:00:00"
    assert prices.rtm_row(rtm(24, 4))[1] == "24:00:00"


def test_rtm_skips_the_energy_weighted_copy():
    assert prices.rtm_row(rtm(1, 1, "LZEW")) is None
    assert prices.rtm_row(rtm(1, 1, "LZ")) is not None


def test_ancillary_names_match_the_stored_ones():
    row = {"deliveryDate": "2026-09-19", "hourEnding": "24:00", "ancillaryType": "REGDN", "MCPC": 2}
    assert prices.mcpc_row(row) == ("2026-09-19", 24, "REG-DOWN", 2)


class Session:
    def __init__(self, pages):
        self.pages, self.urls = pages, []

    def get(self, url):
        self.urls.append(url)
        fields = [{"name": n} for n in rtm(1, 1)]
        record = list(self.pages[len(self.urls) - 1].values())
        return json.dumps({"_meta": {"totalPages": len(self.pages)}, "fields": fields,
                           "data": [record]}).encode()


def test_collect_reads_every_page_and_puts_the_repeated_hour_last():
    session = Session([rtm(2, 1, price=9.0, dst=True), rtm(2, 1, price=5.0)])
    day = dt.date(2026, 9, 19)
    rows = prices.collect(session, "x", False, prices.rtm_row, day, day)
    assert [r[3] for r in rows] == [5.0, 9.0]
    assert "page=2" in session.urls[1]

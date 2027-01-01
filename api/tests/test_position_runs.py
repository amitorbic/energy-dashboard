"""Which settlement run the Position screen shows. Pure functions, no database."""
from datetime import date, datetime

from controllers.portfolio import LATEST_RUN, pick_runs, run_notes

D1, D2 = date(2021, 7, 1), date(2021, 7, 2)
EARLY, LATE = datetime(2026, 1, 1), datetime(2026, 2, 1)


def test_latest_is_the_last_stage_even_if_an_older_run_was_reloaded():
    rows = [(D1, "RTM_INITIAL", LATE), (D1, "RTM_FINAL2", EARLY), (D2, "RTM_INITIAL", EARLY)]
    assert pick_runs(rows, LATEST_RUN) == {D1: "RTM_FINAL2", D2: "RTM_INITIAL"}
    assert pick_runs(rows + [(D1, "RTM_TRUEUP3", EARLY)], LATEST_RUN)[D1] == "RTM_TRUEUP3"


def test_chosen_run_is_kept_and_a_day_without_it_is_not_blank():
    rows = [(D1, "RTM_INITIAL", EARLY), (D1, "RTM_FINAL2", LATE), (D2, "RTM_FINAL2", LATE)]
    picked = pick_runs(rows, "RTM_INITIAL")
    assert picked == {D1: "RTM_INITIAL", D2: "RTM_FINAL2"}
    assert any("RTM_INITIAL has no data" in n for n in run_notes(picked, "RTM_INITIAL", 2))


def test_notes_say_what_is_missing():
    assert "not real values" in run_notes({}, LATEST_RUN, 2)[0]
    assert run_notes({D1: "RTM_INITIAL"}, LATEST_RUN, 1) == ["Actual load from settlement run: RTM_INITIAL."]
    assert "1 of 2 days" in run_notes({D1: "RTM_INITIAL"}, LATEST_RUN, 2)[1]

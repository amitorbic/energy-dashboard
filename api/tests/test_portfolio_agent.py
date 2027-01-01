"""Portfolio agent: a word that can mean two things is never guessed, and every number is the settlement's own."""
import asyncio
from datetime import date

import pytest

from controllers import portfolio_agent_questions as agent
from controllers.portfolio_agent_reader import read_figures, read_time, with_word

TODAY = date(2026, 12, 31)
FORMULAS = ["Net metered load", "Total losses", "Distribution losses", "Load total", "Load Houston", "UFE", "Non-Spin", "Shared charges"]


def read(question, before=None):
    out = read_figures(read_time(question, TODAY)["rest"], FORMULAS, before)
    return "ASK " + out["ask"]["word"] if out["ask"] else "PROFIT" if out["profit"] and not out["figures"] else out["figures"]


@pytest.mark.parametrize("question, means", [
    ("What were losses in July?", "ASK losses"),
    ("what is losses in month of july and what is net meterd load for july", ["energy_losses", "metered_load"]),
    ("How many MWh did we lose in July?", ["energy_losses"]), ("line losses", ["energy_losses"]),
    ("loss percent of load", ["energy_losses"]), ("Did we lose money in July?", "PROFIT"),
    ("What was our loss on the North deals?", "PROFIT"), ("profit and loss for July", "PROFIT"),
    ("losses on our deals in MWh", "ASK losses"), ("price in July", "ASK price"), ("load for July", "ASK load"),
    ("price in Houston", "ASK price"), ("houston hub price", ["price_hb@Houston"]), ("real-time price in west", ["price_lz@West"]),
    ("Average buying rate for Jul'21", ["buying_rate"]), ("deficiency then excess in north", ["deficiency@North", "excess@North"]),
    ("distribution losses", ["formula:Distribution losses"]), ("non-spin", ["formula:Non-Spin"]), ("what is the weather", [])])
def test_other_words_decide_and_with_no_clue_it_asks(question, means):
    assert read(question) == means


def test_the_question_before_helps_only_where_it_settles_it():
    assert read("and losses?", {"figures": ["metered_load"]}) == ["energy_losses"]
    assert read("and losses?", {"figures": ["buying_rate"]}) == "ASK losses"
    assert read("and June?", {"figures": ["excess"]}) == ["excess"]
    assert read("and Houston?", {"figures": ["excess"]}) == ["excess@Houston"]
    assert read("and the weather?", {"figures": ["excess"]}) == []


@pytest.mark.parametrize("question, months, part", [
    ("July", [(None, 7)], False), ("Jul'21", [(2021, 7)], False), ("July 21", [(2021, 7)], False), ("July 2021", [(2021, 7)], False),
    ("2021-07", [(2021, 7)], False), ("07/2021", [(2021, 7)], False), ("last month", [(2026, 11)], False), ("on July 21", [(None, 7)], True),
    ("July 5", [(None, 7)], True), ("5th of July 2021", [(2021, 7)], True), ("07/05/2021", [], True), ("yesterday", [], True),
    ("day-ahead for July", [(None, 7)], False), ("may I ask", [], False), ("in May", [(None, 5)], False), ("June and July", [(None, 6), (None, 7)], False)])
def test_months_as_people_write_them(question, months, part):
    out = read_time(question, TODAY)
    assert (out["months"], out["part_of_month"]) == (months, part)


def test_a_button_asks_the_same_question_without_the_unclear_word():
    assert with_word("Load before losses and loss for July", "losses", "energy losses") == "Load before losses and energy losses for July"
    for word, options in (("losses", ("energy losses", "profit")), ("price", ("average buying rate", "real time price")),
                          ("load", ("net metered load", "total load"))):
        for o in options:
            assert not str(read(with_word(f"{word} in July", word, o))).startswith("ASK")


# ── Answers ──────────────────────────────────────────────────────────────────

def loaded(month="2021-07", run="RTM_INITIAL1", here=31):
    cover = {"loaded": here, "missing": []}
    return {"month": month, "run": run, "days": 31, "own": cover, "market": cover}


def charge(name, value, unit="MWh", problem=None):
    return {"name": name, "value": value, "unit": unit, "month_total": "sum", "problem": problem}


class Db:
    async def execute(self, *_):
        class R:
            def scalars(self):
                return iter(FORMULAS)
        return R()


@pytest.fixture
def ask(monkeypatch):
    def run(question, months=None, charges=None, before=None, ai=None):
        used = []

        async def get_loaded(db):
            return [loaded()] if months is None else months

        async def work_out(db, month, run):
            used.append((month, run))
            c = [charge("Net metered load", 1000.0), charge("Total losses", 60.0), charge("UFE", -2.0)] if charges is None else charges
            return {"month": month, "run": run, "days": 31, "days_loaded": 31, "charges": c}, {"trades": [], "left_out": []}

        async def pick(db, question, formulas):
            if ai is None:
                raise ConnectionError
            return ai
        monkeypatch.setattr(agent.settlement, "get_loaded", get_loaded)
        monkeypatch.setattr(agent.settlement, "work_out", work_out)
        monkeypatch.setattr(agent, "_ai_pick", pick)
        return asyncio.run(agent.answer(Db(), question, before, TODAY)), used
    return run


def test_an_answer_has_its_full_name_unit_month_run_and_days(ask):
    out, used = ask("energy losses in July")
    assert "July 2021\nTotal losses (energy): 60.00 MWh, 6.00% of net metered load, including -2.00 MWh of UFE." in out["text"]
    assert "did not name a year" in out["text"] and out["source"] == "ERCOT run RTM INITIAL1 (the latest loaded), 31 of 31 days"
    assert out["figures"] == [{"name": "Total losses (energy)", "values": [{"value": 60.0, "unit": "MWh"}]}]


def test_nothing_is_worked_out_before_it_knows_what_is_meant(ask):
    out, used = ask("losses in July")
    assert out["kind"] == "ASK" and not used and [o["label"] for o in out["options"]] == ["Energy losses (MWh)", "Profit or loss ($)"]
    out, used = ask(out["options"][1]["question"])
    assert out["kind"] == "NOT_HELD" and not used and "MWh" not in out["text"]


def test_the_latest_run_is_used_unless_one_is_named(ask):
    runs = [loaded(run=r) for r in ("RTM_INITIAL1", "RTM_FINAL1", "RTM_TRUEUP1", "DAM1")]
    assert ask("energy losses July 2021", runs)[1] == [("2021-07", "RTM_TRUEUP1")]
    assert ask("energy losses July 2021 final run", runs)[1] == [("2021-07", "RTM_FINAL1")]
    assert ask("energy losses July 2021", [loaded(run="DAM1")])[0]["kind"] == "MISSING"
    assert "no final run" in ask("energy losses July 2021 final run")[0]["text"]
    out = ask("energy losses July 2021", [loaded(), loaded(run="RTM_OTHER1")])[0]
    assert out["kind"] == "ASK" and ask(out["options"][1]["question"], [loaded(), loaded(run="RTM_OTHER1")])[1] == [("2021-07", "RTM_OTHER1")]


@pytest.mark.parametrize("question, kind, words", [
    ("energy losses June 2021", "MISSING", "June 2021 is not loaded. Loaded: July 2021."), ("losses in June", "MISSING", "June is not loaded"),
    ("energy losses on July 5", "NOT_HELD", "whole month"), ("energy losses June and July", "NOT_HELD", "one month at a time"),
    ("energy losses in 2021", "ASK", "Which month of 2021"), ("energy losses in 2020", "MISSING", "No month of 2020")])
def test_what_is_not_there_is_said_and_never_replaced(ask, question, kind, words):
    out, used = ask(question)
    assert out["kind"] == kind and words in out["text"] and not used


def test_part_of_a_month_and_a_broken_figure_are_named(ask):
    assert "Only 9 of 31 days" in ask("energy losses July 2021", [loaded(here=9)])[0]["text"]
    out = ask("ufe July 2021", charges=[charge("UFE", 5.0, problem="2021-07-03: none of the items it needs are loaded")])[0]
    assert out["kind"] == "MISSING" and "cannot be worked out: 2021-07-03" in out["text"] and "5.00" not in out["text"]


def test_the_ai_is_asked_only_when_no_known_word_is_there(ask):
    out, used = ask("how much electricity vanished in July 2021", ai=(["energy_losses"], "FIGURES", "SERVER"))
    assert out["read_by"] == "SERVER" and "60.00 MWh" in out["text"]
    assert ask("what is the weather", ai=([], "NOT_HELD", "CLOUD"))[0]["text"].startswith("I don't have that.")
    assert "is not answering" in ask("what is the weather")[0]["text"]
    assert "not reasons" in ask("why were energy losses high in July 2021")[0]["text"]

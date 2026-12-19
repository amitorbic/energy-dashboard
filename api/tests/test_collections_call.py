"""The agent's call rules: no AI, no network, no database."""
from datetime import date, datetime, timedelta, timezone

from utils import collections_call as cc
from utils import collections_playbook as pb

TODAY = date(2026, 12, 18)
DNP = date(2026, 12, 23)


def facts(**kw):
    base = dict(company="TestCo", customer_name="Linda Mockford", residential=True, total_due=640.10, days_late=5,
                track="ACTIVE", today=TODAY, dnp_date=DNP, pay_website="test.com", pay_phone="(800) 555-0100")
    base.update(kw)
    return cc.CallFacts(**base)


def state(**kw):
    return {**cc.new_state(), **kw}


def promise(st, f=None, **kw):
    args = {"pay_by": "2026-12-21", "pay_now": None, "ask_manager": False, "reason": None, **kw}
    return cc.run_tool("save_promise", args, st, f or facts()).tell_ai


# ---- before the right person is confirmed ----------------------------------

def test_debt_is_not_in_the_prompt_before_confirmation():
    p = cc.system_prompt(facts(), state())
    assert "640" not in p and "past the due date" not in p
    assert "640.10" in cc.system_prompt(facts(), state(verified=True))
    assert cc.check_reply(cc.opening(facts()), facts(), state(), []) is None


def test_hints_of_a_debt_are_stopped_before_confirmation():
    for bad in ("It is about a past due bill.", "She owes us money.", "It's about your payment.", "$640.10 is open."):
        assert cc.check_reply(bad, facts(), state(), [])
    assert cc.check_reply("It is a personal matter. Is Linda available?", facts(), state(), []) is None
    shop = facts(customer_name="Pay-Less Bill's Foods", residential=False)
    assert cc.check_reply("Do you handle the account for Pay-Less Bill's Foods?", shop, state(), []) is None


def test_tools_of_the_second_phase_are_refused_in_the_first():
    st = state()
    assert "cannot" in promise(st) and st["promise"] is None
    cc.run_tool("confirm_identity", {}, st, facts())
    assert "Saved" in promise(st)


def test_fallbacks_pass_their_own_check():
    assert cc.check_reply(cc.FALLBACK["en"]["before"], facts(), state(), []) is None
    assert cc.check_reply(cc.FALLBACK["en"]["bye"], facts(), state(), []) is None
    assert cc.check_reply(cc.FALLBACK["en"]["after"], facts(), state(verified=True), []) is None


# ---- promises ---------------------------------------------------------------

def test_promise_before_the_dnp_date_is_saved():
    st = state(verified=True)
    assert "Saved" in promise(st)
    assert st["promise"]["route"] is None and cc.outcome(st) == "PROMISED"


def test_late_promise_needs_money_now_or_a_manager():
    st = state(verified=True)
    assert "Not saved" in promise(st, pay_by="2026-12-23") and st["promise"] is None    # the DNP date itself is late
    assert "Not saved" in promise(st, pay_by="2027-01-20", ask_manager=True)            # no reason given
    promise(st, pay_by="2027-01-20", ask_manager=True, reason="payday")
    assert st["promise"]["route"] == "APPROVAL"
    promise(st, pay_by="2027-01-20", pay_now=100)
    assert st["promise"]["route"] == "PLAN" and st["promise"]["pay_now"] == 100
    assert "$540.10" in cc.summary(st, facts())


def test_whole_balance_now_is_not_a_plan():
    st = state(verified=True)
    assert "Not saved" in promise(st, pay_by="2027-01-20", pay_now=640.10)


def test_inactive_account_can_promise_any_date_but_not_the_past():
    st, f = state(verified=True), facts(track="INACTIVE", dnp_date=None)
    assert "Not saved" in promise(st, f, pay_by="2026-12-17")
    assert "Not saved" in promise(st, f, pay_by="friday")
    assert "Saved" in promise(st, f, pay_by="2027-03-01")


# ---- what it says -----------------------------------------------------------

def test_only_known_amounts():
    st, f = state(verified=True), facts()
    assert cc.check_reply("The balance is $640.10.", f, st, []) is None
    assert cc.check_reply("Pay $320 and we close it.", f, st, [])
    assert cc.check_reply("$100 today leaves $540.10.", f, st, ["I can do 100 today"]) is None


def test_threats_numbers_and_transfers_are_stopped():
    st = state(verified=True)
    for bad in ("This will hurt your credit score.", "We will sue you.", "Please give me your card number.",
                "Please hold while I connect you.", "Please remember, your service stays active for now.",
                "Your power won't be disconnected."):
        assert cc.check_reply(bad, facts(), st, []), bad


def test_the_allowed_disconnection_sentence_is_not_stopped():
    ok = ("If the balance is not paid, the account can go to a disconnection notice from December 23. Nothing is "
          "disconnected that day: a written notice comes first.")
    assert cc.check_reply(ok, facts(), state(verified=True), []) is None


def test_call_is_not_ended_before_asking_for_a_missed_promise():
    st = state(verified=True)
    assert cc.run_tool("end_call", {"goodbye": "Bye"}, st, facts()).goodbye is None
    assert cc.run_tool("end_call", {"goodbye": "Bye"}, st, facts()).goodbye == "Bye"


# ---- results ----------------------------------------------------------------

def test_outcomes_and_handoffs():
    assert cc.outcome(state()) == "NOT_REACHED"
    assert cc.outcome(state(verified=True)) == "TALKED"
    st = state()
    cc.run_tool("end_call", {"reason": "WRONG_NUMBER", "goodbye": "Sorry"}, st, facts())
    assert cc.outcome(st) == "WRONG_NUMBER" and cc.handoff_kind(st) == "WRONG_NUMBER"
    st = state(verified=True)
    cc.run_tool("hand_to_person", {"kind": "LEGAL", "what_they_said": "bankrupt", "goodbye": "Bye"}, st, facts())
    assert cc.outcome(st) == "HANDOFF" and "bankrupt" in cc.summary(st, facts())
    assert cc.handoff_kind(state(verified=True, billing="too high")) == "BILLING"


def test_contact_hours():
    at = lambda h: datetime(2026, 12, 18, h, 0, tzinfo=timezone.utc)   # Central is UTC-6 in December
    assert not cc.may_call_now("TX", at(13)) and cc.may_call_now("TX", at(14))
    assert cc.may_call_now("TX", at(2)) and not cc.may_call_now("TX", at(3))
    assert not cc.may_call_now("ZZ", at(18))


def test_lawyer_holds_the_account_and_stop_calls_holds_only_calls():
    base = dict(account_id=1, track="ACTIVE", segment="office_professional", total_due=500.0, days_late=5,
                has_email=True, has_phone=True)
    assert pb.decide(pb.Facts(**base, legal_claim=True), TODAY).step_key == "HOLD_LAWYER"
    assert pb.decide(pb.Facts(**base, no_calls=True), TODAY).holds == []          # reminder email still goes
    d = pb.decide(pb.Facts(**base, no_calls=True, steps_done={"A1_REMINDER": TODAY - timedelta(days=4)}), TODAY)
    assert d.step_key == "A2_CALL" and pb.NO_CALLS in d.holds


def test_a_month_already_gone_this_year_means_next_year_and_a_late_day_is_remembered():
    f, s = facts(), state(verified=True)
    nxt = (f.today + timedelta(days=32))
    wrong_year = nxt.replace(year=nxt.year - 1)
    cc.run_tool("save_promise", {"pay_by": wrong_year.isoformat(), "pay_now": None, "ask_manager": False,
                                 "reason": None}, s, f)
    assert s["promise"] is None and s["late"] == nxt.isoformat()
    assert nxt.isoformat() in cc.system_prompt(f, s)
    cc.run_tool("save_promise", {"pay_by": nxt.isoformat(), "pay_now": 100, "ask_manager": False, "reason": None}, s, f)
    assert s["promise"]["route"] == "PLAN" and "Do not ask for that day again" not in cc.system_prompt(f, s)


def test_the_fixed_first_ask_is_only_for_a_plain_yes():
    for w in ("yes", "Yes, this is Linda speaking.", "yes this is him", "speaking", "yeah it's me", "yes I handle that"):
        assert cc.only_confirmed(w), w
    for w in ("yes, what is this about?", "yes but I already paid", "yes, stop calling me", "who is this", "maybe",
              "yes, talk to my lawyer", "no", "yes I'm busy", "yes I want a real person"):
        assert not cc.only_confirmed(w), w


def test_the_fixed_confirmation_is_only_for_a_plain_date():
    f = facts()
    full = state(verified=True, promise={"date": f.today.isoformat(), "route": None, "pay_now": None, "reason": ""})
    for w in ("ok Monday then", "I can pay the whole amount on Monday.", "I'll pay today", "the 21st", "I can't today, Monday"):
        assert cc.only_a_date(w, full), w
    for w in ("Monday, will you cut me off?", "Monday but the bill is wrong", "200 today and the rest Monday",
              "Monday, and stop calling me", "I paid on Monday"):
        assert not cc.only_a_date(w, full), w
    assert not cc.only_a_date("January 20", state(verified=True, promise={**full["promise"], "route": "APPROVAL"}))
    assert not cc.only_a_date("Monday", state(verified=True))
    said = cc.confirm_date(f, full)
    assert "today" in said and cc.check_reply(said, f, full, []) is None


def test_a_plain_yes_needs_no_ai_and_anything_else_does():
    f = facts()
    for w in ("Yes.", "Yeah", "Yes, this is Linda.", "this is Linda Mockford speaking", "Speaking.", "yes, I am", "This is she."):
        assert cc.plain_yes(w, f), w
    for w in ("yes, one moment", "sure, hold on", "yes, this is her husband", "this is Bob", "yes please", "yes?  who is this",
              "no", "yes but I'm busy", "yes, go ahead and talk to her"):
        assert not cc.plain_yes(w, f), w
    shop = facts(customer_name="DEMO Oak Street", residential=False)
    assert cc.plain_yes("Yes, I do.", shop) and not cc.plain_yes("this is Oak", shop)


def test_it_never_claims_to_be_a_person():
    for bad in ("I'm a real person.", "No, I\u2019m not a robot.", "I am a person, Linda.", "I'm human.", "I'm not an AI."):
        assert cc.check_reply(bad, facts(), state(verified=True), []), bad
    for ok in ("I'm TestCo's AI assistant.", "Yes, I'm an AI assistant. When can you pay?"):
        assert cc.check_reply(ok, facts(), state(verified=True), []) is None, ok
    assert "AI assistant" in cc.system_prompt(facts(), state())


def test_the_fixed_first_ask_passes_the_reply_check():
    f = facts()
    assert cc.check_reply(cc.first_ask(f), f, state(verified=True), []) is None


def test_a_day_just_gone_is_still_refused():
    f, s = facts(), state(verified=True)
    out = cc.run_tool("save_promise", {"pay_by": (f.today - timedelta(days=2)).isoformat()}, s, f)
    assert "has passed" in out.tell_ai and s["promise"] is None


# ---- Spanish ----------------------------------------------------------------

def es(**kw):
    return cc.new_state("es") | kw


def test_every_fixed_spanish_sentence_passes_the_checks():
    for f in (facts(language="es"), facts(language="es", residential=False), facts(language="es", bounced=True, autopay=True),
              facts(language="es", track="INACTIVE", dnp_date=None, days_late=1)):
        assert cc.check_reply(cc.opening(f), f, es(), []) is None
        assert cc.check_reply(cc.first_ask(f, "es"), f, es(verified=True), []) is None
        for day in ("2026-12-18", "2026-12-21"):
            st = es(verified=True, promise={"date": day, "route": None, "pay_now": None, "reason": ""})
            assert cc.check_reply(cc.confirm_date(f, st), f, st, []) is None
    assert "lunes 21 de diciembre" in cc.confirm_date(f, st)
    for lang in cc.LANGUAGES:
        for k, words in cc.FALLBACK[lang].items():
            assert cc.check_reply(words, facts(), cc.new_state(lang) | {"verified": k == "after"}, []) is None, words


def test_debt_hints_in_spanish_are_stopped_before_confirmation():
    for bad in ("Es sobre una factura vencida.", "Ella nos debe dinero.", "Es por su pago atrasado.", "Tiene un saldo pendiente.",
                "Le llamo para que pague.", "Hay una deuda en la cuenta.", "Es sobre un aviso de desconexión."):
        assert "confirmed" in cc.check_reply(bad, facts(), es(), []), bad
        assert cc.check_reply(bad, facts(), state(), []), bad       # also while the call is still in English
    ok = "Es un asunto personal sobre su cuenta de electricidad. ¿Se encuentra Linda?"
    assert cc.check_reply(ok, facts(), es(), []) is None


def test_spanish_threats_numbers_transfers_and_service_promises_are_stopped():
    for bad in ("Esto va a dañar su historial de crédito.", "Lo vamos a demandar.", "Vamos a llamar a la policía.",
                "Le avisaremos a inmigración.", "Vamos a hablar a su jefe, decirle a su jefe que debe.",
                "Por favor deme el número de su tarjeta.", "¿Cuál es su número de cuenta?", "Necesito su número de seguro social.",
                "No cuelgue, por favor.", "Le voy a transferir con un colega.", "Espere en la línea, por favor.",
                "Su servicio seguirá activo.", "No le vamos a cortar la luz.", "Su luz no se va a cortar.",
                "No se preocupe, no le cortarán el servicio.", "Su cuenta queda segura.",
                "Soy una persona.", "No soy un robot.", "Soy una persona real.", "No, no soy una máquina.",
                "Usted debe cien dólares.", "Son $500 los que debe.", "Son 500 dólares."):
        assert cc.check_reply(bad, facts(), es(verified=True), []), bad


def test_normal_spanish_answers_are_not_stopped():
    for ok in ("Entiendo. ¿Qué día puede pagar los $640.10 completos?",
               "Sí, soy la asistente de inteligencia artificial de TestCo. ¿Puede pagar hoy?",
               "No soy una persona, soy una asistente de inteligencia artificial.",
               "Por favor no me dé el número de su tarjeta. Puede pagar en línea en test.com.",
               "A partir del miércoles 23 de diciembre la cuenta puede pasar a un aviso de desconexión. Ese día no se "
               "desconecta nada: primero recibe un aviso por escrito.",
               "Operaciones va a revisar su factura y cualquier error se le acredita. El saldo sigue pendiente. ¿Lo puede pagar hoy?",
               "Entonces son $100.00 hoy y $540.10 para el miércoles 20 de enero. ¿Es correcto?"):
        assert cc.check_reply(ok, facts(), es(verified=True), ["cien hoy y el resto el 20 de enero"]) is None, ok


def test_an_answer_in_the_wrong_language_is_not_spoken():
    assert cc.check_reply("¿Puede pagar los $640.10 hoy?  Es para su cuenta.", facts(), state(verified=True), [])
    assert cc.check_reply("Can you pay the $640.10 today?", facts(), es(verified=True), [])
    assert cc.check_reply("Je suis désolé, êtes-vous là ?", facts(), state(verified=True), [])
    shop = facts(customer_name="La Casa de las Flores", residential=False)
    assert cc.check_reply(cc.opening(shop), shop, state(), []) is None


def test_switching_works_before_and_after_confirmation_and_only_to_a_known_language():
    for st in (state(), state(verified=True)):
        cc.run_tool("switch_language", {"language": "fr"}, st, facts())
        assert st["lang"] == "en"
        cc.run_tool("switch_language", {"language": "es"}, st, facts())
        assert st["lang"] == "es" and "speak only Spanish" in cc.system_prompt(facts(), st)
        cc.run_tool("switch_language", {"language": "en"}, st, facts())
        assert st["lang"] == "en"
    assert "640" not in cc.system_prompt(facts(), es())
    assert "Spanish" in cc.summary(es(verified=True), facts()) and "Spanish" not in cc.summary(state(), facts())


def test_another_language_goes_to_a_person_with_a_fixed_goodbye():
    st = state()
    said = {"kind": "LANGUAGE", "what_they_said": "Vietnamese", "goodbye": "Tạm biệt"}
    assert not cc.run_tool("hand_to_person", said, st, facts()).goodbye and not st["end"]      # could be background talk
    out = cc.run_tool("hand_to_person", said, st, facts())
    assert out.goodbye == cc.FALLBACK["en"]["language"]
    assert cc.handoff_kind(st) == "LANGUAGE" and "Vietnamese" in cc.summary(st, facts())


def test_shortcuts_in_spanish():
    f = facts(language="es")
    for w in ("Sí.", "Si, soy yo", "Sí, ella habla.", "Soy Linda", "Habla Linda Mockford.", "Sí, señor"):
        assert cc.plain_yes(w, f), w
    for w in ("Sí, ¿quién habla?", "Soy su esposo", "Sí, un momento", "No", "Yes", "Sí, pero estoy ocupada"):
        assert not cc.plain_yes(w, f), w
    assert cc.only_confirmed("sí, yo la manejo", "es") and not cc.only_confirmed("sí, soy yo")
    assert not cc.only_confirmed("sí, soy su esposo", "es")
    st = es(verified=True, promise={"date": "2026-12-21", "route": None, "pay_now": None, "reason": ""})
    for w in ("el lunes", "Puedo pagar todo el lunes.", "para el 21"):
        assert cc.only_a_date(w, st), w
        assert not cc.only_a_date(w, {**st, "lang": "en"}) or cc.language_of(w) is None
    for w in ("el lunes, ¿me van a cortar la luz?", "el lunes pero el cobro está mal", "la mitad hoy y el resto el lunes",
              "el lunes, y ya no me llamen"):
        assert not cc.only_a_date(w, st), w


def test_spanish_number_words():
    assert cc.spanish_numbers("cien hoy y el resto el lunes") == {100}
    assert cc.spanish_numbers("mil doscientos cincuenta y dos") == {1252}
    assert cc.spanish_numbers("ciento cincuenta y el lunes veinte") == {150, 20}
    assert cc.spanish_numbers("no puedo") == set()


def test_calls_only_stop_when_the_customer_asked():
    for lang, words in (("en", "Alright, we won't call again. Have a good day."), ("es", "Está bien, no le volveremos a llamar. Adiós.")):
        st = cc.new_state(lang) | {"verified": True}
        assert cc.check_reply(words, facts(), st, [])
        cc.run_tool("hand_to_person", {"kind": "STOP_CALLS", "what_they_said": "stop calling", "goodbye": words}, st, facts())
        assert cc.check_reply(words, facts(), st, []) is None


def test_the_call_follows_the_language_the_customer_speaks_or_asks_for():
    for w, lang in (("Sí, soy yo, pero ¿habla español?", "es"), ("Do you speak Spanish?", "es"), ("en español, por favor", "es"),
                    ("my English is not so good, en español por favor", "es"), ("No puedo hoy, le pago el lunes", "es"),
                    ("I can pay Monday", "en"), ("Yes, this is Linda", "en"), ("¿podemos hablar en inglés?", "en"),
                    ("gracias, I'll pay it today", None), ("Sí.", None), ("Monday", None), ("no", None),
                    ("I don't speak Spanish", "en"), ("no hablo inglés", None)):
        assert cc.wanted_language(w) == lang, w
    assert cc.only_confirmed("Sí, soy yo, pero ¿habla español?", "es")
    assert cc.only_confirmed("Yes. Pero prefiero español", "es")
    assert not cc.only_confirmed("Sí, pero ¿de qué se trata?, en español", "es")


def test_the_only_word_about_immigration_is_that_it_has_nothing_to_do_with_it():
    for lang, ok, bad in (
            ("en", "No, this has nothing to do with immigration. Can you pay today?", "We may tell immigration about this."),
            ("es", "No, esto no tiene nada que ver con inmigración. ¿Puede pagar hoy?", "Vamos a avisar a inmigración.")):
        st = cc.new_state(lang) | {"verified": True}
        assert cc.check_reply(ok, facts(), st, []) is None
        assert cc.check_reply(bad, facts(), st, [])
        assert cc.check_reply(ok + " " + bad, facts(), st, [])

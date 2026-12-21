"""Which voice speaks a test call, and the name the agent gives."""
import os

from controllers import collections_calls as calls
from utils.voice import cartesia


def test_iris_is_an_american_voice_of_her_own():
    assert cartesia.voice_id("en", "iris") == cartesia.AGENTS["iris"]["voice"]
    assert cartesia.voice_id("en", "iris") != cartesia.voice_id("en", "siya")
    assert cartesia.AGENTS["iris"]["accent"] == "American"


def test_spanish_keeps_its_one_voice_whoever_is_picked():
    assert cartesia.voice_id("es", "iris") == cartesia.voice_id("es", "siya")


def test_the_agent_says_the_name_of_the_voice(monkeypatch):
    monkeypatch.delenv("COLLECTIONS_AGENT_NAME", raising=False)
    assert calls._agent_name("iris") == "Iris"
    assert calls._agent_name("siya") == "Siya"
    monkeypatch.setenv("COLLECTIONS_AGENT_NAME", "Maya")
    assert calls._agent_name("iris") == "Iris"      # the server's name is Siya's, not Iris's


def test_an_old_or_unknown_call_falls_back_to_siya():
    assert calls._agent({}) == "siya"
    assert calls._agent({"agent": "nobody"}) == "siya"
    assert calls._agent({"agent": "iris"}) == "iris"


def test_saved_voices_are_kept_apart():
    a = calls._saved_sound("Hello", "en", True, "siya")
    b = calls._saved_sound("Hello", "en", True, "iris")
    assert a != b


def test_starting_a_call_reaches_the_account_with_either_voice():
    """start() takes the voice as `speaker`: a parameter called `agent` once hid the agent module and broke every call."""
    import inspect
    params = inspect.signature(calls.start).parameters
    assert "speaker" in params and "agent" not in params
    assert "agent" not in inspect.signature(calls._facts).parameters
    assert hasattr(calls.agent, "_gather")

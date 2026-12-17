"""A fresh install has every optional feature off. These check that "off" is quiet, and that the setup helpers work."""
import importlib.util
import os
import re
import stat
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from conftest import FakeClaude, envelope, said, settings
from test_extras import NOW, OPUS, TOKEN, World
from voicebridge.alexa import Skill
from voicebridge.brain import VOICE_RULES, Brain, voice_rules
from voicebridge.config import Settings
from voicebridge.hub import Hub
from voicebridge.store import Store

ROOT = Path(__file__).parent.parent
needs_root = pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() != 0, reason="the script needs root")


@pytest.fixture
def bare(tmp_path):
    """The skill with only the required settings, plus whatever a test switches on."""
    def make(**over):
        world, claude = World(), FakeClaude({OPUS: "An answer."})
        http = httpx.AsyncClient(transport=httpx.MockTransport(world))
        skill = Skill(settings(answer_deadline=6.5, **over), Brain(claude), Hub(), Store(tmp_path / "bare.db"), http)
        skill.extras.feeds.clock = lambda: NOW

        async def say(intent):
            return said(await skill.handle(envelope(intent), time.monotonic()))
        return SimpleNamespace(world=world, say=say)
    return make


async def test_nothing_optional_is_set_up(bare):
    h = bare()
    assert await h.say("BriefingIntent") == "Good morning. Alerts are not set up yet."
    assert await h.say("FindPhoneIntent") == "Phone messages are not set up yet."
    assert await h.say("SendToPhoneIntent") == "Phone messages are not set up yet."
    assert (await h.say("AMAZON.HelpIntent")).endswith(
        "or pause everything. You can also say remember that, followed by something to keep.")
    assert h.world.requests == []       # a feature that is off never calls out


async def test_help_names_only_what_is_set_up(bare):
    assert (await bare(ntfy_token=TOKEN).say("AMAZON.HelpIntent")).endswith(
        "You can also say find my phone, send that to my phone, or remember that, followed by something to keep.")
    assert "You can also say good morning, find my phone" in await bare(
        ntfy_token=TOKEN, ntfy_alerts_topic="server-alerts").say("AMAZON.HelpIntent")


async def test_where_the_home_is():
    assert "in a home.\n" in VOICE_RULES and "where the user lives" in VOICE_RULES
    rules = voice_rules("Leeds", "GB")
    assert "in a home in Leeds, GB.\n" in rules and "units usual in Leeds, GB" in rules
    for kwargs, location in (({}, None), ({"city": "Leeds", "country": "GB", "tz": "Europe/London"},
                                          {"type": "approximate", "timezone": "Europe/London", "city": "Leeds",
                                           "country": "GB"})):
        claude = FakeClaude({OPUS: "<say>Yes.</say>"})
        await Brain(claude, **kwargs).answer("is it raining")
        call = claude.calls[0]
        assert call["tools"][0].get("user_location") == location
        assert call["system"] == voice_rules(kwargs.get("city", ""), kwargs.get("country", ""))


def test_settings_defaults_and_checks(monkeypatch, capsys):
    for name in list(os.environ):
        if name.startswith(("NTFY_", "HOME_", "ANTHROPIC_")) or name == "VOICE_TZ":
            monkeypatch.delenv(name)
    for name, value in {"MY_CLAUDE_KEY": " k ", "ANTHROPIC_API_KEY_ENV": "MY_CLAUDE_KEY", "ALEXA_SKILL_ID": "s",
                        "AGENT_TOKEN": "t" * 40, "HOME_COUNTRY": "gb"}.items():
        monkeypatch.setenv(name, value)
    s = Settings.from_env()
    assert s.anthropic_api_key == "k" and s.home_country == "GB" and s.timezone == "UTC"
    assert (s.ntfy_alerts_topic, s.ntfy_token, s.home_city) == ("", "", "")

    for name, value, complaint in (("MY_CLAUDE_KEY", "", "MY_CLAUDE_KEY"), ("HOME_COUNTRY", "Britain", "HOME_COUNTRY")):
        with monkeypatch.context() as m:
            m.setenv(name, value)
            with pytest.raises(SystemExit) as stop:
                Settings.from_env()
            assert stop.value.code == 78 and complaint in capsys.readouterr().err


@needs_root
def test_configure_saves_settings(tmp_path):
    env = tmp_path / "voice-bridge.env"
    env.write_text("# mine\nAGENT_TOKEN=keep\nVOICE=Brian\nVOICE=Emma\nALEXA_SKILL_ID=old")
    env.chmod(0o640)
    os.chown(env, 0, 1)

    def run(text, *args):
        return subprocess.run(["bash", str(ROOT / "deploy" / "configure.sh"), *args], input=text, capture_output=True,
                              text=True, env={"PATH": os.environ["PATH"], "VOICE_BRIDGE_ENV": str(env)})
    saved = run('# from the setup page\n\nVOICE=Amy\nALEXA_SKILL_ID=amzn1.ask.skill.new\nHOME_CITY="New York"\n'
                "NTFY_TOPIC=my-phone\nPRESENCE_TOKEN=" + "p" * 64 + "\n")
    assert saved.returncode == 0, saved.stderr
    assert env.read_text() == ("# mine\nAGENT_TOKEN=keep\nVOICE=Amy\nALEXA_SKILL_ID=amzn1.ask.skill.new\n"
                               'HOME_CITY="New York"\nNTFY_TOPIC=my-phone\nPRESENCE_TOKEN=' + "p" * 64 + "\n")
    # an apostrophe is only safe for systemd inside double quotes, even with no space in the value
    assert run("HOME_CITY=O'Fallon\n").returncode == 0 and 'HOME_CITY="O\'Fallon"\n' in env.read_text()
    assert run('HOME_CITY="New York"\n').returncode == 0
    info = env.stat()
    assert stat.S_IMODE(info.st_mode) == 0o640 and (info.st_uid, info.st_gid) == (0, 1)
    assert "pppp" not in saved.stdout + saved.stderr and "New York" not in saved.stdout

    before = env.read_text()
    for bad, complaint in (("VOICE=Amy\nALEXA_SKIL_ID=x\n", "ALEXA_SKIL_ID: not a setting"),
                           ("sk-ant-pasted-on-its-own\n", "line 1: not a setting"),
                           ('HOME_CITY=a"b\n', "HOME_CITY: quotes"), ("", "no settings given")):
        refused = run(bad)
        assert refused.returncode == 1 and complaint in refused.stderr and env.read_text() == before
        assert "sk-ant" not in refused.stdout + refused.stderr

    shown = run("", "--show")
    assert shown.returncode == 0 and "PRESENCE_TOKEN=(set, hidden)\n" in shown.stdout
    assert "AGENT_TOKEN=(set, hidden)\n" in shown.stdout and "HOME_CITY=New York\n" in shown.stdout
    assert "keep" not in shown.stdout and "pppp" not in shown.stdout
    assert run("", "--ask", "ANTHROPIC_API_KEY").returncode == 1        # no terminal to ask on
    assert sorted(p.name for p in tmp_path.iterdir()) == ["voice-bridge.env"]


def test_every_setting_is_in_the_example_file(monkeypatch):
    """configure.sh only accepts names from the example file, so nothing the service reads may be missing from it."""
    read = set()
    real = os.environ.get
    monkeypatch.setattr(os.environ, "get", lambda name, *default: (read.add(name), real(name, *default))[1],
                        raising=False)
    for name, value in {"ANTHROPIC_API_KEY": "k", "ALEXA_SKILL_ID": "s", "AGENT_TOKEN": "t" * 40}.items():
        monkeypatch.setenv(name, value)
    Settings.from_env()
    example = (ROOT / "deploy" / "voice-bridge.env.example").read_text()
    listed = {line.split("=")[0] for line in example.splitlines() if line[:1].isupper() and "=" in line}
    assert read - listed <= {"ALEXA_VERIFY", "DATA_DIR"}       # test-only switch, and a path systemd sets up
    assert listed <= read


def test_setup_page_is_current_and_self_contained():
    spec = importlib.util.spec_from_file_location("setup_build", ROOT / "setup" / "build.py")
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    page = (ROOT / "setup" / "index.html").read_text(encoding="utf-8")
    assert build.render(page) == page, "run: python setup/build.py"
    assert "default-src 'none'" in page                                    # the browser blocks all network use
    assert not re.search(r"""(src|href|action)=["'](?!#)""", page)         # and the page loads nothing anyway
    assert not re.search(r"\b(fetch|XMLHttpRequest|WebSocket|sendBeacon|EventSource)\b", page)

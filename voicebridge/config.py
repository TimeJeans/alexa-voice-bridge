"""Settings, read once from the environment (/etc/voice-bridge.env under systemd)."""
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path


def _flag(name: str, default: str) -> bool:
    return os.environ.get(name, default).strip().lower() in ("1", "true", "yes", "on")


def _text(name: str, default: str) -> str:
    return os.environ.get(name, "").strip() or default


def _csv(name: str) -> list[str]:
    return [v.strip() for v in os.environ.get(name, "").split(",") if v.strip()]


@dataclass
class Settings:
    anthropic_api_key: str = ""
    skill_id: str = ""                 # amzn1.ask.skill.... (requests for any other skill are rejected)
    user_ids: list[str] = field(default_factory=list)  # optional allowlist of Alexa userIds
    device_ids: list[str] = field(default_factory=list)  # optional allowlist of Alexa deviceIds
    require_presence: bool = False     # answer only while a machine at home reports the phone on home Wi-Fi
    presence_minutes: float = 10.0     # how long after the last sighting still counts as home
    presence_token: str = ""           # that machine's own secret; it can report the phone and nothing else
    # Phone messages are optional: a blank token = off
    ntfy_url: str = "http://127.0.0.1:2586"
    ntfy_token: str = ""               # blank = phone messages are off; deploy/setup-ntfy.sh fills it in
    ntfy_topic: str = "voice-bridge"   # messages to the phone
    ntfy_alerts_topic: str = ""        # read for the morning briefing
    home_city: str = ""                # told to Claude and to web search, so "near me" means something
    home_country: str = ""             # two-letter country code, such as GB
    verify_alexa: bool = True          # only ever switched off by the test suite
    agent_token: str = ""              # shared secret the PC agents present
    public_port: int = 8093            # Alexa endpoint, published through Tailscale Funnel
    agent_port: int = 8094             # agent hub + healthz, published tailnet-only
    data_dir: Path = Path("/var/lib/voice-bridge")
    default_device: str = ""           # used when no device is named and several are online
    answer_deadline: float = 6.5       # seconds we allow ourselves before replying to Alexa (its limit is 8)
    log_question_text: bool = True     # store question text in the question log
    timezone: str = "UTC"              # VOICE_TZ, an IANA name such as Europe/London
    memory_hours: float = 6.0          # an exchange is forgotten after this long
    memory_turns: int = 100            # and only this many are kept; 0 in either turns memory off
    voice: str = ""                    # "" = Alexa's own voice, or Amy, Brian, Emma (British)

    @classmethod
    def from_env(cls) -> "Settings":
        s = cls(
            # ANTHROPIC_API_KEY_ENV names another variable to read the key from, if it already lives in one
            anthropic_api_key=os.environ.get(_text("ANTHROPIC_API_KEY_ENV", "ANTHROPIC_API_KEY"), "").strip(),
            skill_id=os.environ.get("ALEXA_SKILL_ID", "").strip(),
            user_ids=_csv("ALEXA_USER_IDS"),
            device_ids=_csv("ALEXA_DEVICE_IDS"),
            require_presence=_flag("REQUIRE_PRESENCE", "0"),
            presence_minutes=float(os.environ.get("PRESENCE_MINUTES", "10")),
            presence_token=os.environ.get("PRESENCE_TOKEN", "").strip(),
            ntfy_url=_text("NTFY_URL", cls.ntfy_url),
            ntfy_token=_text("NTFY_TOKEN", ""),
            ntfy_topic=_text("NTFY_TOPIC", cls.ntfy_topic),
            ntfy_alerts_topic=_text("NTFY_ALERTS_TOPIC", cls.ntfy_alerts_topic),
            home_city=_text("HOME_CITY", cls.home_city),
            home_country=_text("HOME_COUNTRY", cls.home_country).upper(),
            verify_alexa=_flag("ALEXA_VERIFY", "1"),
            agent_token=os.environ.get("AGENT_TOKEN", "").strip(),
            public_port=int(os.environ.get("PUBLIC_PORT", "8093")),
            agent_port=int(os.environ.get("AGENT_PORT", "8094")),
            data_dir=Path(os.environ.get("DATA_DIR", "/var/lib/voice-bridge")),
            default_device=os.environ.get("DEFAULT_DEVICE", "").strip().lower(),
            answer_deadline=float(os.environ.get("ANSWER_DEADLINE", "6.5")),
            log_question_text=_flag("LOG_QUESTION_TEXT", "1"),
            timezone=_text("VOICE_TZ", cls.timezone),
            memory_hours=float(os.environ.get("MEMORY_HOURS", "6")),
            memory_turns=int(os.environ.get("MEMORY_TURNS", "100")),
            voice=os.environ.get("VOICE", "").strip().capitalize(),
        )
        s.check()
        return s

    def check(self) -> None:
        key_name = _text("ANTHROPIC_API_KEY_ENV", "ANTHROPIC_API_KEY")
        missing = [n for n, v in ((key_name, self.anthropic_api_key), ("AGENT_TOKEN", self.agent_token)) if not v]
        if self.verify_alexa and not self.skill_id:
            missing.append("ALEXA_SKILL_ID")
        if self.require_presence and len(self.presence_token) < 32:
            missing.append("PRESENCE_TOKEN (at least 32 characters)")
        if self.voice not in ("", "Amy", "Brian", "Emma"):
            missing.append("a valid VOICE (blank, Amy, Brian or Emma)")
        if self.home_country and not (len(self.home_country) == 2 and self.home_country.isalpha()):
            missing.append("a two-letter HOME_COUNTRY, such as GB")
        problem = ("missing settings: " + ", ".join(missing) if missing
                   else "AGENT_TOKEN must be at least 32 characters" if len(self.agent_token) < 32 else "")
        if problem:
            print(f"voice-bridge: {problem} (see /etc/voice-bridge.env)", file=sys.stderr)
            raise SystemExit(78)     # EX_CONFIG: the systemd unit does not restart on this

"""Agent hub: PCs long-poll for media commands; the Alexa side drops commands in."""
import asyncio
import time
from dataclasses import dataclass, field

POLL_HOLD = 25.0     # seconds a poll is held open when there is nothing to do
PICKUP_WAIT = 2.5    # seconds we wait for an agent to collect a command
RECENT = 10.0        # an agent between two polls still counts as online for this long

# Version 1 agents know one play/pause key, and silently ignore actions they have never heard of.
V1_ACTIONS = {"pause": "play_pause", "play": "play_pause"}
NEEDS_V2 = {"lock", "sleep"}


class AgentTooOld(Exception):
    """The agent on that PC does not know this action."""


@dataclass
class _Command:
    payload: dict
    picked: asyncio.Event = field(default_factory=asyncio.Event)
    cancelled: bool = False
    too_old: bool = False


@dataclass
class _Device:
    queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    waiting: int = 0
    last_seen: float = 0.0
    version: int = 1


class Hub:
    def __init__(self):
        self._devices: dict[str, _Device] = {}

    def _device(self, name: str) -> _Device:
        return self._devices.setdefault(name, _Device())

    def online(self) -> list[str]:
        now = time.monotonic()
        return sorted(n for n, d in self._devices.items() if d.waiting or now - d.last_seen < RECENT)

    def versions(self) -> dict[str, int]:
        return {n: self._devices[n].version for n in self.online()}

    async def poll(self, name: str, hold: float = POLL_HOLD, version: int = 1) -> list[dict]:
        """Called by an agent. Returns as soon as there is a command, or [] after `hold` seconds."""
        d = self._device(name)
        d.version = version
        d.waiting += 1
        try:
            deadline = time.monotonic() + hold
            while True:
                try:
                    cmd = await asyncio.wait_for(d.queue.get(), max(0.0, deadline - time.monotonic()))
                except asyncio.TimeoutError:
                    return []
                if cmd.cancelled:        # sender gave up on it; never deliver a stale command
                    continue
                action = cmd.payload["action"]
                cmd.too_old = version < 2 and action in NEEDS_V2
                cmd.picked.set()
                if cmd.too_old:
                    continue
                return [cmd.payload if version >= 2 else
                        {**cmd.payload, "action": V1_ACTIONS.get(action, action)}]
        finally:
            d.waiting -= 1
            d.last_seen = time.monotonic()

    async def send(self, name: str, payload: dict, wait: float = PICKUP_WAIT) -> bool:
        """Queue a command and report whether an agent collected it in time. Raises AgentTooOld."""
        cmd = _Command(payload)
        self._device(name).queue.put_nowait(cmd)
        try:
            await asyncio.wait_for(cmd.picked.wait(), wait)
        except asyncio.TimeoutError:
            cmd.cancelled = True
            return False
        if cmd.too_old:
            raise AgentTooOld(name)
        return True

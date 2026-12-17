"""Is the owner's phone on the home Wi-Fi? The NAS posts a heartbeat each time it sees it."""
import time


class Presence:
    """Starts as "not home", so a restart or a silent NAS refuses until the next heartbeat."""

    def __init__(self, grace_seconds: float, clock=time.monotonic):
        self._grace, self._clock, self._seen = grace_seconds, clock, None

    def seen(self) -> None:
        self._seen = self._clock()

    def age(self) -> float | None:
        return None if self._seen is None else self._clock() - self._seen

    def home(self) -> bool:
        age = self.age()
        return age is not None and age <= self._grace

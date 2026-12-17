"""Question log and conversation memory (SQLite). Run `python -m voicebridge.store` for a summary."""
import sqlite3
import sys
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS turns (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL,
    question TEXT,
    model TEXT,
    effort TEXT,
    total_ms INTEGER,
    delivered TEXT,
    in_tokens INTEGER,
    out_tokens INTEGER,
    searches INTEGER,
    error TEXT
)"""
MEMORY_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL,
    uid TEXT NOT NULL,
    question TEXT NOT NULL,
    answer TEXT NOT NULL
)"""

FACTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS facts (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL,
    uid TEXT NOT NULL,
    fact TEXT NOT NULL
)"""


class Store:
    def __init__(self, path: Path | str, keep_text: bool = True):
        self._db = sqlite3.connect(str(path))
        self._db.execute(SCHEMA)
        self._db.execute(MEMORY_SCHEMA)
        self._db.execute(FACTS_SCHEMA)
        self._db.commit()
        self._keep_text = keep_text

    def log(self, question: str, result, delivered: str) -> None:
        self._db.execute(
            "INSERT INTO turns (ts, question, model, effort, total_ms, delivered, in_tokens, out_tokens,"
            " searches, error) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (time.time(), question if self._keep_text else None, result.model, result.effort, result.total_ms,
             delivered, result.in_tokens, result.out_tokens, result.searches, result.error))
        self._db.commit()

    # Memory: an exchange is deleted once it is older than `hours`, or more than `turns` newer ones exist.
    def recall(self, uid: str, hours: float, turns: int) -> list[dict]:
        self._db.execute("DELETE FROM memory WHERE ts < ?", (time.time() - hours * 3600,))
        self._db.execute("DELETE FROM memory WHERE uid = ? AND id NOT IN"
                         " (SELECT id FROM memory WHERE uid = ? ORDER BY id DESC LIMIT ?)", (uid, uid, turns))
        self._db.commit()
        history = []
        for question, answer in self.rows("SELECT question, answer FROM memory WHERE uid = ? ORDER BY id", uid):
            history += [{"role": "user", "content": question}, {"role": "assistant", "content": answer}]
        return history

    def remember(self, uid: str, question: str, answer: str) -> None:
        self._db.execute("INSERT INTO memory (ts, uid, question, answer) VALUES (?,?,?,?)",
                         (time.time(), uid, question[:500], answer[:2000]))
        self._db.commit()

    def forget(self, uid: str) -> None:
        self._db.execute("DELETE FROM memory WHERE uid = ?", (uid,))
        self._db.commit()

    # Facts: kept until the user asks for one to be forgotten. Oldest first.
    def facts(self, uid: str) -> list[tuple[int, str]]:
        return self.rows("SELECT id, fact FROM facts WHERE uid = ? ORDER BY id", uid)

    def add_fact(self, uid: str, fact: str) -> None:
        self._db.execute("INSERT INTO facts (ts, uid, fact) VALUES (?,?,?)", (time.time(), uid, fact))
        self._db.commit()

    def drop_fact(self, uid: str, fact_id: int) -> None:
        self._db.execute("DELETE FROM facts WHERE uid = ? AND id = ?", (uid, fact_id))
        self._db.commit()

    def rows(self, sql: str, *args):
        return self._db.execute(sql, args).fetchall()


def report(path: str, last: int = 20) -> None:
    s = Store(path)
    print(f"{'model':<18} {'effort':<7} {'n':>4} {'direct':>7} {'median_ms':>10} {'max_ms':>7} {'errors':>7}")
    for model, effort, n, direct, mx, err in s.rows(
            "SELECT model, effort, COUNT(*), SUM(delivered='direct'), MAX(total_ms), SUM(error IS NOT NULL)"
            " FROM turns GROUP BY model, effort ORDER BY 3 DESC"):
        times = [r[0] for r in s.rows("SELECT total_ms FROM turns WHERE model=? AND effort=? ORDER BY 1",
                                      model, effort)]
        print(f"{model:<18} {effort:<7} {n:>4} {direct:>7} {times[len(times) // 2]:>10} {mx:>7} {err:>7}")
    print(f"\nlast {last} questions (newest first)")
    for ts, q, model, effort, ms, delivered, searches, err in s.rows(
            "SELECT ts, question, model, effort, total_ms, delivered, searches, error FROM turns"
            " ORDER BY id DESC LIMIT ?", last):
        when = time.strftime("%d %b %H:%M", time.localtime(ts))
        print(f"{when}  {model} {effort} {ms:>6}ms  {delivered:<8} searches={searches} "
              f"{'ERROR ' + err + ' ' if err else ''}{(q or '(text not logged)')[:80]}")


if __name__ == "__main__":
    report(sys.argv[1] if len(sys.argv) > 1 else "/var/lib/voice-bridge/questions.db")

"""Gemini adapter with a hard daily call ceiling. Replaceable: anything with generate_json(prompt, schema) works.

The key comes from GEMINI_API_KEY (never logged: it is a Secret and goes in a header, not the URL).
GEMINI_MODEL picks the first model; GEMINI_DAILY_CALLS caps its calls per UTC day. default_llm() adds the
free Gemma models behind it (each with its own daily cap): a page goes to the next model when one is busy,
fails or has used its day. When every model is used up, callers get BudgetExhausted and leave work queued;
there is no paid fallback.
"""

import json
import os
import sqlite3
import urllib.error
import urllib.request
from datetime import datetime, timezone

from gradcrawl.credentials import Secret

DEFAULT_MODEL = "gemini-3.5-flash-lite"  # gemini-2.5-flash is closed to new API keys
# Free-tier fallbacks and their daily request limits. Slower and busier than Gemini (tested 2026-12-10: about 85%
# of Gemini's verified facts, ~90 s a page), so they only read what Gemini's daily quota leaves.
FALLBACK = (("gemma-4-31b-it", 14_000), ("gemma-4-26b-a4b-it", 14_000))
API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class BudgetExhausted(Exception):
    pass


class LLMError(Exception):
    pass


def daily_limit() -> int:
    n = int(os.environ.get("GEMINI_DAILY_CALLS", "200"))
    if n < 0:
        raise ValueError("GEMINI_DAILY_CALLS must be >= 0")
    return n


class CallBudget:
    """Counts model calls per UTC day in the manifest database."""

    def __init__(self, conn: sqlite3.Connection, limit: int, model: str | None = None):
        self.conn, self.limit, self.model = conn, limit, model
        conn.execute("create table if not exists llm_calls (day text primary key, calls integer not null)")

    def today(self) -> str:
        day = datetime.now(timezone.utc).date().isoformat()
        return f"{day} {self.model}" if self.model else day  # the first model keeps the plain-day row

    def used(self) -> int:
        r = self.conn.execute("select calls from llm_calls where day = ?", (self.today(),)).fetchone()
        return r[0] if r else 0

    def take(self) -> None:
        if self.used() >= self.limit:
            raise BudgetExhausted(f"daily model call ceiling of {self.limit} reached")
        with self.conn:
            self.conn.execute("insert into llm_calls (day, calls) values (?, 1)"
                              " on conflict (day) do update set calls = calls + 1", (self.today(),))


class Gemini:
    def __init__(self, budget: CallBudget, model: str | None = None, timeout: float = 60):
        self.key = Secret("GEMINI_API_KEY")
        self.model = model or os.environ.get("GEMINI_MODEL") or DEFAULT_MODEL
        self.budget, self.timeout = budget, timeout

    def _post(self, body: dict) -> str:
        self.budget.take()
        req = urllib.request.Request(
            API.format(model=self.model), data=json.dumps(body).encode(), method="POST",
            headers={"Content-Type": "application/json", "x-goog-api-key": self.key.reveal()},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read())
            return data["candidates"][0]["content"]["parts"][0]["text"]
        except urllib.error.HTTPError as e:
            raise LLMError(f"Gemini HTTP {e.code}") from None
        except (urllib.error.URLError, TimeoutError) as e:
            raise LLMError(f"Gemini unreachable: {e}") from None
        except (KeyError, IndexError, TypeError, json.JSONDecodeError):
            raise LLMError("Gemini returned no content") from None

    def generate_json(self, prompt: str, schema: dict) -> dict:
        text = self._post({
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json", "responseSchema": schema},
        })
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            raise LLMError("Gemini returned invalid JSON") from None

    def generate_text(self, prompt: str, temperature: float = 0.7) -> str:
        return self._post({
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": temperature},
        }).strip()


class Chain:
    """Tries each model in order. A busy or failing model hands the page to the next one; a model that keeps
    failing is left out for the rest of the run. BudgetExhausted only when no model is left."""

    def __init__(self, models: list, max_failures: int = 10):
        self.models, self.max_failures, self.failures = models, max_failures, {}
        self.last_model = None

    def _call(self, use):
        errors, tried = [], False
        for m in self.models:
            if self.failures.get(m.model, 0) >= self.max_failures:
                continue
            try:
                out = use(m)
            except BudgetExhausted:
                continue
            except LLMError as e:
                tried = True
                self.failures[m.model] = self.failures.get(m.model, 0) + 1
                errors.append(f"{m.model}: {e}")
                continue
            self.failures[m.model], self.last_model = 0, m.model
            return out
        if not tried:
            raise BudgetExhausted("no model left today")
        raise LLMError("; ".join(errors))

    def generate_json(self, prompt: str, schema: dict) -> dict:
        return self._call(lambda m: m.generate_json(prompt, schema))

    def generate_text(self, prompt: str, temperature: float = 0.7) -> str:
        return self._call(lambda m: m.generate_text(prompt, temperature))


def default_llm(conn: sqlite3.Connection) -> Chain:
    """Gemini first (GEMINI_DAILY_CALLS a day), then the free Gemma models. Raises ValueError without a key."""
    first = Gemini(CallBudget(conn, daily_limit()))
    rest = [Gemini(CallBudget(conn, limit, model), model=model, timeout=180)  # Gemma often needs 1-2 minutes
            for model, limit in FALLBACK if model != first.model]
    return Chain([first, *rest])

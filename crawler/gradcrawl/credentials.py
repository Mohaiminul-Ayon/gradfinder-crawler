"""E1-02.07/.08: secrets come from the environment, print as their name only, and are masked in logs."""

import logging
import os
import re

_revealed: set[str] = set()


class Secret:
    def __init__(self, name: str):
        value = os.environ.get(name, "")
        if not value:
            raise ValueError(f"secret {name} is not set in the environment")
        self.name, self._value = name, value
        _revealed.add(value)

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return f"<secret {self.name}>"

    __str__ = __repr__


PATTERNS = [
    (re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|token|secret|password|passwd)(\s*[=:]\s*|\"\s*:\s*\")([^\s&\"',;]+)"),
     r"\1\2***"),
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]+"), r"\1 ***"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"), "***"),  # Google API key shape
    (re.compile(r"(https?://)[^/\s:@]+:[^/\s@]+@"), r"\1***@"),  # credentials in URLs
]


def redact(text: str) -> str:
    for value in _revealed:
        text = text.replace(value, "***")
    for rx, repl in PATTERNS:
        text = rx.sub(repl, text)
    return text


class Redactor(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        msg = redact(record.getMessage())
        if msg != record.getMessage():
            record.msg, record.args = msg, ()
        return True


def install_redactor() -> None:
    """Attach to every root handler, so records from all loggers are masked before they are written."""
    for handler in logging.getLogger().handlers:
        if not any(isinstance(f, Redactor) for f in handler.filters):
            handler.addFilter(Redactor())

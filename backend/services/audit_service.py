from __future__ import annotations

import hashlib
import json
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


SENSITIVE_FRAGMENTS = ("path", "target", "key", "token", "cookie", "secret")


class AuditService:
    def __init__(self, log_path: Path) -> None:
        self.log_path = log_path
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def record(
        self,
        event: str,
        outcome: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        entry = {
            "timestamp": datetime.now(UTC).isoformat(),
            "event": event,
            "outcome": outcome,
            "details": self._sanitize(details or {}),
        }
        with self._lock:
            with self.log_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        if not self.log_path.exists():
            return []
        lines = self.log_path.read_text(encoding="utf-8").splitlines()
        result: list[dict[str, Any]] = []
        for line in reversed(lines[-limit:]):
            try:
                result.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return result

    @classmethod
    def fingerprint(cls, value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]

    @classmethod
    def _sanitize(cls, value: Any, key: str = "") -> Any:
        if any(fragment in key.lower() for fragment in SENSITIVE_FRAGMENTS):
            return f"[redacted:{cls.fingerprint(str(value))}]"
        if isinstance(value, dict):
            return {k: cls._sanitize(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [cls._sanitize(item, key) for item in value]
        return value


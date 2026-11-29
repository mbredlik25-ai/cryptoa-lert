"""Crypto Opportunity Alert - Deduplication module.

Prevents duplicate alerts for the same opportunity while allowing
truly new events to trigger new notifications.

Design: fast synchronous path (no AI) for most decisions.
"""

import difflib
import logging
import time
from dataclasses import dataclass
from typing import Any


logger = logging.getLogger("crypto_alert.dedup")


@dataclass
class AlertRecord:
    dedup_key: str
    asset: str | None
    event_type: str | None
    summary: str | None
    created_at: float


class Deduplicator:
    """
    Fast dedup — synchronous, no AI calls.

    Decision logic:
    1. Exact dedup_key match → compare summaries
       - Numeric diff (different price/spread %) → "update"
       - >30% text diff → "update"
       - Otherwise → "skip"
    2. Partial key overlap (same asset+event) → "update" (conservative)
    3. No match → "send"
    """

    def __init__(self, dedup_config: Any, **kwargs):
        self._config = dedup_config
        self._history: list[AlertRecord] = []

    def check(self, new_key: str | None, asset: str | None,
              event_type: str | None, summary: str | None) -> str:
        """
        Fast dedup check. No AI calls.

        Returns: "send", "skip", or "update"
        """
        if not self._config.enabled or new_key is None:
            return "send"

        now = time.time()
        cutoff = now - self._config.history_window_minutes * 60
        self._history = [a for a in self._history if a.created_at > cutoff]

        for existing in self._history:
            if not existing.dedup_key:
                continue

            if existing.dedup_key == new_key:
                return self._quick_check(summary, existing.summary)

            if self._keys_related(existing.dedup_key, new_key):
                # Different keys for related events → treat as update
                return "update"

        return "send"

    @staticmethod
    def _extract_numbers(text: str) -> set[str]:
        """Extract unique numeric values from text (percentages and bare numbers)."""
        import re
        # Match percentages first, then bare numbers
        percents = set(re.findall(r'\d+\.?\d*\s*%', text))
        # Remove numbers that are already captured as percentages
        bare = set(re.findall(r'(?<!\d\.)\b\d+\.?\d*\b(?!\s*%)', text))
        return percents | bare

    @staticmethod
    def _quick_check(new_summary: str | None, old_summary: str | None) -> str:
        """Detect significant update via numbers + text similarity."""
        if not new_summary or not old_summary:
            return "update"
        if new_summary == old_summary:
            return "skip"

        old_nums = Deduplicator._extract_numbers(old_summary)
        new_nums = Deduplicator._extract_numbers(new_summary)

        # Same numbers → same event, skip
        if old_nums == new_nums and old_nums:
            return "skip"

        # Different numbers → significant update
        if old_nums and new_nums and old_nums != new_nums:
            return "update"

        # No numbers in either — text similarity
        sim = difflib.SequenceMatcher(None, new_summary, old_summary).ratio()
        if sim > 0.6:
            return "skip"
        return "update"

    @staticmethod
    def _keys_related(key_a: str, key_b: str) -> bool:
        parts_a = set(key_a.split("_"))
        parts_b = set(key_b.split("_"))
        return len(parts_a & parts_b) >= 2

    def record_alert(self, dedup_key: str, asset: str | None,
                     event_type: str | None, summary: str | None):
        self._history.append(AlertRecord(
            dedup_key=dedup_key, asset=asset, event_type=event_type,
            summary=summary, created_at=time.time(),
        ))
        if len(self._history) > self._config.max_tracked_alerts:
            self._history = self._history[-self._config.max_tracked_alerts:]

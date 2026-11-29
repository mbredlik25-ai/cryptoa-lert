"""Crypto Opportunity Alert - Pushover integration."""

import asyncio
import json
import logging
import time
from typing import Any

import aiohttp

from .config import PushoverConfig


logger = logging.getLogger("crypto_alert.pushover")

PUSHOVER_API = "https://api.pushover.net/1/messages.json"


class PushoverClient:
    """Async Pushover client for critical crypto alerts."""

    def __init__(self, config: PushoverConfig):
        self._config = config
        self._session: aiohttp.ClientSession | None = None

    async def init(self):
        self._session = aiohttp.ClientSession()

    async def close(self):
        if self._session:
            await self._session.close()

    async def send(self, asset: str | None, event_type: str,
                   summary: str, reason: str, confidence: float) -> dict[str, Any] | None:
        """Send a Pushover notification. Retries on failure."""
        if not self._config.enabled:
            logger.info(f"[TEST MODE] Would send Pushover: {asset} {event_type}: {summary}")
            return {"mock": True, "status": 1}

        title = f"CRYPTO ALERT: {asset or '?'} — {event_type}"
        message = f"{summary}\n\n{reason}\nConfidence: {confidence:.0%}"

        payload = {
            "token": self._config.api_token,
            "user": self._config.user_key,
            "title": title,
            "message": message,
            "priority": self._config.priority,
            "sound": self._config.sound,
        }
        if self._config.priority == 2:
            payload["retry"] = self._config.retry
            payload["expire"] = self._config.expire
        if self._config.device:
            payload["device"] = self._config.device

        last_error = None
        for attempt in range(3):
            try:
                result = await self._do_send(payload, title)
                if result is not None:
                    return result
                last_error = "HTTP error"
            except Exception as e:
                last_error = str(e)

            if attempt < 2:
                await asyncio.sleep(1.0 * (attempt + 1))

        logger.error(f"Pushover failed after 3 attempts: {last_error}")
        return None

    async def _do_send(self, payload: dict, title: str) -> dict | None:
        """Single Pushover send attempt."""
        start = time.monotonic()
        async with self._session.post(
            PUSHOVER_API, json=payload,
            timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            resp_text = await resp.text()
            latency = (time.monotonic() - start) * 1000

            if resp.status == 200:
                data = json.loads(resp_text)
                logger.info(f"Pushover sent OK ({latency:.0f}ms): {data.get('request')}")
                return data
            else:
                logger.error(f"Pushover failed ({resp.status}): {resp_text[:200]}")
                return None

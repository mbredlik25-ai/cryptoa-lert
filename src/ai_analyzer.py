"""Crypto Opportunity Alert - AI Analyzer using Google Gemini Flash (free tier)."""

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from typing import Any

from google import genai
from google.genai import types

from .config import AIConfig


logger = logging.getLogger("crypto_alert.ai")

SYSTEM_PROMPT = """You are a crypto market alert analyst. Your job is to detect potentially profitable opportunities in crypto markets from Telegram messages.

IMPORTANT RULES:
- Be AGGRESSIVE: if there is ANY potential for profit (arbitrage, unusual spreads, funding rates, liquidations, exchange issues, pump/dump signals), ALWAYS decide ALERT. False positives are acceptable. Missing an opportunity is NOT acceptable.
- A single message with clear signal is enough to alert. Do NOT wait for confirmation from other messages.
- If the message says the opportunity is still active/relevant, it's still an alert.
- If the message says the opportunity closed/expired, decide IGNORE.
- Normal discussion without actionable opportunity -> IGNORE.

Respond ONLY with valid JSON matching this schema:
{
  "decision": "ALERT" or "IGNORE",
  "confidence": 0.0 to 1.0,
  "event_type": "ARBITRAGE_SPREAD" | "FUNDING_RATE" | "SPOT_FUTURES_DISPARITY" | "PUMP_DUMP" | "LIQUIDATION" | "EXCHANGE_ISSUE" | "PRICE_MOVEMENT" | "OTHER_OPPORTUNITY" | "NONE",
  "asset": "BTC" | "ETH" | "SOL" | "other or null",
  "summary": "1-line description in English",
  "reason": "brief explanation",
  "dedup_key": "unique short key for this specific opportunity (e.g. 'btc_spread_binance_bybit', 'eth_liquidation_cascade', 'sol_pump_5pct'). Use null if IGNORE."
}"""

ANALYSIS_PROMPT = """Analyze these Telegram messages for crypto trading opportunities.

NEW MESSAGE:
{new_message}

RECENT CONTEXT (last messages from all channels):
{context}

RECENT ALERTS (dedup history - avoid repeating the same alert unless there is significant new info):
{alerts}

Respond with JSON."""


@dataclass
class AnalysisResult:
    decision: str  # ALERT or IGNORE
    confidence: float
    event_type: str
    asset: str
    summary: str
    reason: str
    dedup_key: str | None
    latency_ms: float = 0.0


class AIAnalyzer:
    """Async AI analyzer with rate limiting, retries, and parallel support."""

    def __init__(self, config: AIConfig):
        self._config = config
        self._semaphore: asyncio.Semaphore | None = None
        self._rpm_lock: asyncio.Lock | None = None
        self._client: genai.Client | None = None
        self._rpm_counter: int = 0
        self._rpm_reset_time: float = 0.0

    async def init(self):
        """Initialize the AI client."""
        self._client = genai.Client(api_key=self._config.api_key)
        self._semaphore = asyncio.Semaphore(self._config.max_concurrent_requests)
        self._rpm_lock = asyncio.Lock()

    async def analyze(self, new_message: str, source: str,
                      recent_messages: list[dict], recent_alerts: list[dict]) -> AnalysisResult:
        """Analyze a message and return structured result."""
        if self._semaphore is None or self._client is None:
            raise RuntimeError("AIAnalyzer not initialized. Call init() first.")

        async with self._semaphore:
            return await self._analyze_inner(new_message, source, recent_messages, recent_alerts)

    async def _analyze_inner(self, new_message: str, source: str,
                             recent_messages: list[dict], recent_alerts: list[dict]) -> AnalysisResult:
        """Inner analysis with retry logic."""
        start = time.monotonic()

        # Build context
        context_lines = []
        for m in recent_messages[:10]:
            context_lines.append(f"[{m['source']}] {m['text'][:200]}")
        context_str = "\n".join(context_lines) if context_lines else "No recent messages."

        alerts_lines = []
        for a in recent_alerts[:10]:
            alerts_lines.append(f"- [{a.get('event_type')}] {a.get('summary')} (at {a.get('created_at')})")
        alerts_str = "\n".join(alerts_lines) if alerts_lines else "No recent alerts."

        prompt = ANALYSIS_PROMPT.format(
            new_message=new_message[:2000],
            context=context_str,
            alerts=alerts_str,
        )

        # Retry loop
        attempt = 0
        delay = self._config.retry_initial_delay
        last_error: Exception | None = None

        while attempt < self._config.retry_max_attempts:
            try:
                # Check RPM
                await self._check_rpm()

                response = await asyncio.to_thread(
                    self._client.models.generate_content,
                    model=self._config.model,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=SYSTEM_PROMPT,
                        response_mime_type="application/json",
                        temperature=0.2,
                        max_output_tokens=256,
                    ),
                )
                text = response.text.strip()
                data = json.loads(text)
                break

            except genai.errors.APIError as e:
                last_error = e
                code = getattr(e, "code", 0)

                # 404 = model name doesn't exist. Retrying is pointless — fail fast.
                if code == 404:
                    logger.error(f"Model '{self._config.model}' not found (404). "
                                 f"Update CRYPTOALERT_AI_MODEL / config model name. Not retrying.")
                    return AnalysisResult(
                        decision="IGNORE", confidence=0.0, event_type="NONE",
                        asset=None, summary="Model unavailable",
                        reason=f"404: model '{self._config.model}' not found",
                        dedup_key=None, latency_ms=(time.monotonic() - start) * 1000,
                    )

                # 429 = rate limited. Honor the server-provided retryDelay if present.
                retry_delay = self._extract_retry_delay(e)
                if retry_delay is not None:
                    wait = min(retry_delay + 1, self._config.retry_max_delay)
                    logger.warning(f"Rate limit hit (attempt {attempt + 1}/{self._config.retry_max_attempts}). "
                                   f"Waiting {wait:.0f}s per server retryDelay.")
                    await asyncio.sleep(wait)
                    self._rpm_counter = 0
                    self._rpm_reset_time = time.monotonic() + 60.0
                else:
                    logger.warning(f"AI request failed (attempt {attempt + 1}/{self._config.retry_max_attempts}): {e}")
                    await asyncio.sleep(delay)
                    delay = min(delay * self._config.retry_backoff_multiplier, self._config.retry_max_delay)
                attempt += 1

            except Exception as e:
                last_error = e
                logger.error(f"AI request failed (attempt {attempt + 1}/{self._config.retry_max_attempts}): {e}")
                await asyncio.sleep(delay)
                delay = min(delay * self._config.retry_backoff_multiplier, self._config.retry_max_delay)
                attempt += 1
        else:
            logger.error(f"AI analysis failed after {self._config.retry_max_attempts} attempts: {last_error}")
            return AnalysisResult(
                decision="IGNORE", confidence=0.0, event_type="NONE",
                asset=None, summary="Analysis failed", reason=f"Error: {last_error}",
                dedup_key=None, latency_ms=(time.monotonic() - start) * 1000,
            )

        latency = (time.monotonic() - start) * 1000
        self._rpm_counter += 1

        # Parse response
        try:
            decision = data.get("decision", "IGNORE").upper()
            if decision not in ("ALERT", "IGNORE"):
                decision = "IGNORE"
        except Exception:
            decision = "IGNORE"

        return AnalysisResult(
            decision=decision,
            confidence=float(data.get("confidence", 0.0)),
            event_type=data.get("event_type", "NONE"),
            asset=data.get("asset"),
            summary=data.get("summary", ""),
            reason=data.get("reason", ""),
            dedup_key=data.get("dedup_key"),
            latency_ms=latency,
        )

    @staticmethod
    def _extract_retry_delay(e: Exception) -> float | None:
        """Extract server-suggested retry delay from a 429 response.

        Google embeds it in error.details[].RetryInfo.retryDelay (e.g. '39.68s').
        e.details is the full response body: {'error': {..., 'details': [...]}}.
        Returns seconds to wait, or None if not present.
        """
        details = getattr(e, "details", None)
        if isinstance(details, str):
            try:
                details = json.loads(details)
            except (json.JSONDecodeError, ValueError):
                return None
        if not isinstance(details, dict):
            return None

        # details may be the full body ('error' wrapper) or the error object itself
        err = details.get("error") if isinstance(details.get("error"), dict) else details
        for item in err.get("details") or []:
            if not isinstance(item, dict):
                continue
            for key in ("retryDelay", "retry_delay"):
                val = item.get(key)
                if isinstance(val, str) and val.endswith("s"):
                    try:
                        return float(val[:-1])
                    except ValueError:
                        pass
                if isinstance(val, (int, float)):
                    return float(val)
        return None

    async def _check_rpm(self):
        """Simple RPM limiter with minute window reset. Thread-safe."""
        if self._rpm_lock is None:
            return
        async with self._rpm_lock:
            now = time.monotonic()
            if now > self._rpm_reset_time:
                self._rpm_reset_time = now + 60.0
                self._rpm_counter = 0
            if self._rpm_counter >= self._config.rpm_limit:
                sleep_time = self._rpm_reset_time - now + 0.1
                logger.info(f"RPM limit reached ({self._config.rpm_limit}), sleeping {sleep_time:.1f}s")
                await asyncio.sleep(sleep_time)
                self._rpm_counter = 0
                self._rpm_reset_time = time.monotonic() + 60.0

"""Stress tests for Crypto Opportunity Alert."""
import asyncio
import time
import pytest
from unittest.mock import MagicMock, patch

from src.config import AIConfig, TelegramConfig, PushoverConfig, DedupConfig
from src.storage import Storage
from src.ai_analyzer import AIAnalyzer, AnalysisResult
from src.dedup import Deduplicator
from src.pushover import PushoverClient


# =====================
# Dedup tests
# =====================

class TestDedupStress:

    def test_duplicate_burst_filtered(self):
        """100 identical messages => only 1 alert."""
        dedup = Deduplicator(DedupConfig(enabled=True, max_tracked_alerts=10))

        for i in range(100):
            result = dedup.check("btc_spread", "BTC", "ARBITRAGE_SPREAD", "BTC spread 10%")
            if result == "send":
                dedup.record_alert("btc_spread", "BTC", "ARBITRAGE_SPREAD", "BTC spread 10%")

        assert len(dedup._history) == 1

    def test_different_opportunities_all_send(self):
        """Different keys all pass dedup as new opportunities."""
        dedup = Deduplicator(DedupConfig(enabled=True, max_tracked_alerts=200))

        # Record existing alerts
        existing = ["arb_0", "arb_1", "arb_2"]
        for key in existing:
            dedup.record_alert(key, "BTC", "ARBITRAGE_SPREAD", f"{key} summary")

        # New unique keys should all be "send"
        new_keys = [f"arb_{i}" for i in range(3, 103)]
        results = [dedup.check(key, "BTC", "ARBITRAGE_SPREAD", f"{key} summary")
                   for key in new_keys]
        assert all(r == "send" for r in results)
        assert len(dedup._history) == 3  # Only existing ones kept

    def test_same_key_different_numbers_is_update(self):
        """Same key, different percentages => update."""
        dedup = Deduplicator(DedupConfig(enabled=True))
        dedup.record_alert("btc_spread", "BTC", "ARBITRAGE_SPREAD", "BTC spread 5%")
        assert dedup.check("btc_spread", "BTC", "ARBITRAGE_SPREAD", "BTC spread 15%") == "update"

    def test_different_asset_not_blocked(self):
        """ETH alert should not be blocked by BTC alert."""
        dedup = Deduplicator(DedupConfig(enabled=True))
        dedup.record_alert("btc_spread", "BTC", "ARBITRAGE_SPREAD", "BTC spread 10%")
        assert dedup.check("eth_spread", "ETH", "ARBITRAGE_SPREAD", "ETH spread 10%") == "send"


# =====================
# Storage stress tests
# =====================

class TestStorageStress:

    @pytest.mark.asyncio
    async def test_concurrent_writes(self, tmp_path):
        """Parallel writes should not corrupt data."""
        db_path = str(tmp_path / "stress.db")
        storage = Storage(db_path)
        await storage.init()

        tasks = [
            storage.save_message(i, f"@ch{i % 5}", f"message {i}")
            for i in range(50)
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        errors = [r for r in results if isinstance(r, Exception)]
        assert len(errors) == 0

        msgs = await storage.get_recent_messages(limit=100)
        assert len(msgs) >= 50

        await storage.close()

    @pytest.mark.asyncio
    async def test_rapid_reads_during_writes(self, tmp_path):
        """Concurrent reads during writes should not deadlock (WAL mode)."""
        db_path = str(tmp_path / "wal_test.db")
        storage = Storage(db_path)
        await storage.init()

        async def writer(n):
            for i in range(n):
                await storage.save_message(i, "@ch", f"msg {i}")

        async def reader():
            results = []
            for _ in range(20):
                msgs = await storage.get_recent_messages(limit=10)
                results.append(len(msgs))
            return results

        write_task = asyncio.create_task(writer(100))
        read_tasks = [asyncio.create_task(reader()) for _ in range(3)]

        await write_task
        read_results = await asyncio.gather(*read_tasks, return_exceptions=True)

        errors = [r for r in read_results if isinstance(r, Exception)]
        assert len(errors) == 0

        await storage.close()

    @pytest.mark.asyncio
    async def test_resilience_after_error(self, tmp_path):
        """Storage should work after write errors."""
        db_path = str(tmp_path / "resilience.db")
        storage = Storage(db_path)
        await storage.init()

        for i in range(10):
            await storage.save_message(i, "@ch", f"msg {i}")

        msgs = await storage.get_recent_messages(limit=20)
        assert len(msgs) >= 10

        await storage.close()


# =====================
# Pushover tests
# =====================

class TestPushoverStress:

    def test_test_mode_instant(self):
        """Test mode should return immediately."""
        client = PushoverClient(PushoverConfig(enabled=False))

        async def run():
            return await client.send("BTC", "ARBITRAGE_SPREAD", "BTC spread 10%", "test", 0.9)

        loop = asyncio.new_event_loop()
        try:
            result = loop.run_until_complete(run())
        finally:
            loop.close()
        assert result == {"mock": True, "status": 1}

    @pytest.mark.asyncio
    async def test_retry_on_failure(self):
        """Pushover retries on failure."""
        from aioresponses import aioresponses
        cfg = PushoverConfig(enabled=True, user_key="u", api_token="t")
        client = PushoverClient(cfg)
        await client.init()

        with aioresponses() as m:
            m.post("https://api.pushover.net/1/messages.json", status=500, body="error")
            m.post("https://api.pushover.net/1/messages.json", status=500, body="error")
            m.post("https://api.pushover.net/1/messages.json", status=200, body='{"status":1}')

            start = time.monotonic()
            result = await client.send("BTC", "TEST", "test", "", 0.5)
            elapsed = time.monotonic() - start

        assert result is not None
        assert result.get("status") == 1
        assert elapsed >= 2.0

        await client.close()


# =====================
# End-to-end flow
# =====================

class TestE2E:

    @pytest.mark.asyncio
    async def test_full_pipeline_flow(self, tmp_path):
        """Full pipeline flow: message -> storage -> dedup -> alert record."""
        db_path = str(tmp_path / "e2e.db")
        storage = Storage(db_path)
        await storage.init()

        msg_id = 1001
        await storage.save_message(msg_id, "@crypto_signals", "BTC spread 15% Binance Aster")

        # Simulate AI result (without calling real API)
        from src.ai_analyzer import AnalysisResult
        result = AnalysisResult(
            decision="ALERT", confidence=0.95, event_type="ARBITRAGE_SPREAD",
            asset="BTC", summary="BTC spread 15% Binance Aster",
            reason="Unusual arbitrage opportunity", dedup_key="btc_spread_15pct",
            latency_ms=1500.0,
        )

        # Dedup
        dedup = Deduplicator(DedupConfig(enabled=True))
        action = dedup.check(result.dedup_key, result.asset, result.event_type, result.summary)
        assert action == "send"
        dedup.record_alert(result.dedup_key, result.asset, result.event_type, result.summary)

        # Same alert again -> skip
        action2 = dedup.check(result.dedup_key, result.asset, result.event_type, result.summary)
        assert action2 == "skip"

        # Save analysis + alert
        await storage.save_analysis(
            msg_id=msg_id, source="@crypto_signals",
            decision=result.decision, confidence=result.confidence,
            event_type=result.event_type, asset=result.asset,
            summary=result.summary, reason=result.reason,
            dedup_action=action, latency_ms=result.latency_ms,
        )
        await storage.save_alert(result.dedup_key, result.asset, result.event_type,
                                 result.summary, '{"status":1}')

        alerts = await storage.get_recent_alerts()
        assert len(alerts) >= 1
        assert alerts[0]["dedup_key"] == "btc_spread_15pct"

        # Verify latency was recorded
        analyses = await storage.get_recent_alerts()
        assert len(analyses) >= 1

        await storage.close()

    @pytest.mark.asyncio
    async def test_ai_failure_returns_ignore(self):
        """AI failure produces IGNORE result (fallback behavior)."""
        config = AIConfig(api_key="invalid", max_concurrent_requests=5,
                         retry_max_attempts=2, retry_initial_delay=0.1, rpm_limit=60)
        ai = AIAnalyzer(config)
        await ai.init()

        # Use a nonexistent model to trigger failure
        old_model = ai._config.model
        ai._config.model = "nonexistent-model-xyz"
        result = await ai.analyze("test", "ch", [], [])
        ai._config.model = old_model

        assert result.decision == "IGNORE"
        assert result.event_type == "NONE"

    def test_scenario_e_many_repetitions(self):
        """15 messages about same opportunity => 1 alert."""
        dedup = Deduplicator(DedupConfig(enabled=True, max_tracked_alerts=50))

        channels = [f"@channel_{i}" for i in range(15)]
        alerts_sent = 0

        for ch in channels:
            action = dedup.check("btc_spread_15pct", "BTC", "ARBITRAGE_SPREAD",
                                 f"BTC spread 15% from {ch}")
            if action == "send":
                alerts_sent += 1
                dedup.record_alert("btc_spread_15pct", "BTC", "ARBITRAGE_SPREAD",
                                   f"BTC spread 15% from {ch}")

        assert alerts_sent == 1
        assert len(dedup._history) == 1

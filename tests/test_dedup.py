"""Tests for deduplication module."""
import asyncio
import time
import pytest
from unittest.mock import MagicMock

from src.dedup import Deduplicator, AlertRecord
from dataclasses import dataclass


class FakeDedupConfig:
    enabled = True
    max_tracked_alerts = 20
    history_window_minutes = 60


class FakeDedupConfigDisabled:
    enabled = False
    max_tracked_alerts = 20
    history_window_minutes = 60


def test_dedup_disabled():
    dedup = Deduplicator(FakeDedupConfigDisabled())
    assert dedup.check("btc_spread", "BTC", "ARBITRAGE_SPREAD", "BTC spread 10%") == "send"


def test_no_key_sends():
    dedup = Deduplicator(FakeDedupConfig())
    assert dedup.check(None, "BTC", "ARBITRAGE_SPREAD", "BTC spread 10%") == "send"


def test_exact_key_same_summary_skips():
    dedup = Deduplicator(FakeDedupConfig())
    dedup.record_alert("btc_spread_binance", "BTC", "ARBITRAGE_SPREAD", "BTC spread 10%")
    result = dedup.check("btc_spread_binance", "BTC", "ARBITRAGE_SPREAD", "BTC spread 10%")
    assert result == "skip"


def test_exact_key_different_numbers_updates():
    """BTC spread 5% vs BTC spread 15% = different opportunity."""
    dedup = Deduplicator(FakeDedupConfig())
    dedup.record_alert("btc_spread_binance", "BTC", "ARBITRAGE_SPREAD", "BTC spread 5%")
    result = dedup.check("btc_spread_binance", "BTC", "ARBITRAGE_SPREAD", "BTC spread 15%")
    assert result == "update"


def test_exact_key_different_text_updates():
    """Different wording with same numbers = same event, skip."""
    dedup = Deduplicator(FakeDedupConfig())
    dedup.record_alert("btc_spread_binance", "BTC", "ARBITRAGE_SPREAD",
                       "BTC spread between Binance and Bybit is 10%")
    result = dedup.check("btc_spread_binance", "BTC", "ARBITRAGE_SPREAD",
                         "Binance Bybit BTC spread 10%")
    assert result == "skip"


def test_new_key_sends():
    dedup = Deduplicator(FakeDedupConfig())
    dedup.record_alert("btc_spread_binance", "BTC", "ARBITRAGE_SPREAD", "BTC spread 10%")
    result = dedup.check("eth_liquidation", "ETH", "LIQUIDATION", "ETH liquidation cascade")
    assert result == "send"


def test_different_asset_not_blocked():
    """ETH alert should not be blocked by BTC alert."""
    dedup = Deduplicator(FakeDedupConfig())
    dedup.record_alert("btc_spread_binance", "BTC", "ARBITRAGE_SPREAD", "BTC spread 10%")
    result = dedup.check("eth_spread_binance", "ETH", "ARBITRAGE_SPREAD", "ETH spread 10%")
    assert result == "update"  # Different asset → re-alert


def test_related_keys_different_numbers_update():
    """btc_spread_5pct vs btc_spread_15pct → update."""
    dedup = Deduplicator(FakeDedupConfig())
    dedup.record_alert("btc_spread_5pct", "BTC", "ARBITRAGE_SPREAD", "BTC spread 5%")
    result = dedup.check("btc_spread_15pct", "BTC", "ARBITRAGE_SPREAD", "BTC spread 15%")
    assert result == "update"


def test_history_cleanup():
    """Old alerts should be cleaned up after history window."""
    dedup = Deduplicator(FakeDedupConfig())
    # Add an alert with timestamp 2 hours ago
    record = AlertRecord(
        dedup_key="btc_spread_old", asset="BTC", event_type="ARBITRAGE_SPREAD",
        summary="BTC spread 10%", created_at=time.time() - 7200,
    )
    dedup._history = [record]
    # check() should clean it up and return "send"
    result = dedup.check("btc_spread_new", "BTC", "ARBITRAGE_SPREAD", "BTC spread 12%")
    assert result == "send"
    assert len(dedup._history) == 0


def test_max_tracked_alerts():
    dedup = FakeDedupConfig()
    dedup.max_tracked_alerts = 3
    d = Deduplicator(dedup)
    for i in range(5):
        d.record_alert(f"event_{i}", "BTC", "TEST", f"Event {i}")
    assert len(d._history) == 3
    assert d._history[0].dedup_key == "event_2"


def test_scenario_a_same_event_different_phrasing():
    """BTC spread 10%, Спред BTC 10%, Binance Aster спред 10% → same event."""
    dedup = Deduplicator(FakeDedupConfig())
    dedup.record_alert("btc_spread_binance_aster", "BTC", "ARBITRAGE_SPREAD", "BTC spread 10%")
    # Same key = same event
    assert dedup.check("btc_spread_binance_aster", "BTC", "ARBITRAGE_SPREAD",
                       "Binance Aster BTC spread 10%") == "skip"


def test_scenario_b_different_percentages():
    """BTC spread 5% then BTC spread 12% → new opportunity."""
    dedup = Deduplicator(FakeDedupConfig())
    dedup.record_alert("btc_spread", "BTC", "ARBITRAGE_SPREAD", "BTC spread 5%")
    assert dedup.check("btc_spread", "BTC", "ARBITRAGE_SPREAD", "BTC spread 12%") == "update"


def test_scenario_d_single_clear_signal():
    """Single message Aster BTC spread 15% → should be able to send."""
    dedup = Deduplicator(FakeDedupConfig())
    # No prior alerts → should send
    assert dedup.check("btc_spread_aster_15pct", "BTC", "ARBITRAGE_SPREAD",
                       "Aster BTC spread 15%") == "send"


def test_scenario_c_closed_opportunity():
    """'Spread 10% closed' after 'Spread 10%' → skip (same event)."""
    dedup = Deduplicator(FakeDedupConfig())
    dedup.record_alert("btc_spread_closed", "BTC", "ARBITRAGE_SPREAD", "BTC spread 10%")
    # Same numbers → same event, skip
    result = dedup.check("btc_spread_closed", "BTC", "ARBITRAGE_SPREAD",
                         "BTC spread 10% opportunity closed")
    assert result == "skip"

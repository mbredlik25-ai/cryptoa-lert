"""Crypto Opportunity Alert - Main application entry point."""

import asyncio
import logging
import signal
import sys
from pathlib import Path

from src.config import load_config
from src.logger import setup_logging
from src.storage import Storage
from src.telegram_listener import TelegramListener
from src.ai_analyzer import AIAnalyzer, AnalysisResult
from src.dedup import Deduplicator
from src.pushover import PushoverClient

logger = logging.getLogger("crypto_alert.main")


MAX_CONCURRENT_TASKS = 30


class CryptoAlertApp:
    """Main application orchestrator."""

    def __init__(self, config_path: str = "config.yaml"):
        self._cfg = load_config(config_path)
        self._log = setup_logging(level="INFO")

        # Use persistent storage if mounted (Railway volume -> /data)
        import os
        data_dir = os.environ.get("CRYPTOALERT_DATA_DIR", "")
        if not data_dir and os.path.isdir("/data"):
            data_dir = "/data"
        if data_dir:
            session_dir = os.path.join(data_dir, "session")
            os.makedirs(session_dir, exist_ok=True)
            self._cfg.database = {"path": os.path.join(data_dir, "alerts.db")}
            self._cfg.telegram.session_name = os.path.join(session_dir, "crypto_alert")
            self._log.info(f"Using persistent data dir: {data_dir}")

        self._storage = Storage(self._cfg.database.get("path", "alerts.db"))
        self._telegram = TelegramListener(self._cfg.telegram)
        self._telegram._storage = self._storage
        self._ai = AIAnalyzer(self._cfg.ai)
        self._dedup = Deduplicator(self._cfg.dedup)
        self._pushover = PushoverClient(self._cfg.pushover)

        self._message_queue: asyncio.Queue | None = None
        self._running = False
        self._task_semaphore: asyncio.Semaphore | None = None

    async def run(self):
        """Start the application."""
        self._log.info("=" * 60)
        self._log.info("Crypto Opportunity Alert starting...")
        self._log.info(f"Channels: {self._cfg.telegram.channels}")
        self._log.info(f"AI model: {self._cfg.ai.model}")
        self._log.info(f"Pushover enabled: {self._cfg.pushover.enabled}")
        self._log.info("=" * 60)

        await self._storage.init()
        await self._ai.init()
        await self._pushover.init()

        self._message_queue = asyncio.Queue(maxsize=500)
        self._task_semaphore = asyncio.Semaphore(MAX_CONCURRENT_TASKS)
        self._running = True

        try:
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGINT, signal.SIGTERM):
                loop.add_signal_handler(sig, lambda: asyncio.create_task(self._shutdown()))
        except NotImplementedError:
            pass

        catch_up = await self._telegram.start(self._message_queue)
        self._log.info(f"Catch-up: {len(catch_up)} missed messages")

        if catch_up:
            self._log.info("Processing catch-up messages...")
            await self._process_batch(catch_up)

        self._log.info("Starting main loop...")
        processor = asyncio.create_task(self._process_loop(), name="processor")

        try:
            while self._running:
                await asyncio.sleep(1)
        except asyncio.CancelledError:
            pass

        processor.cancel()
        try:
            await processor
        except asyncio.CancelledError:
            pass
        await self._shutdown_cleanup()
        self._log.info("Shutdown complete")

    async def _process_batch(self, messages: list[dict]):
        """Process a batch of messages with bounded concurrency."""
        tasks = []
        for msg in messages:
            if not self._running:
                break
            await self._task_semaphore.acquire()
            task = asyncio.create_task(self._process_message(msg))
            task.add_done_callback(lambda t: self._task_semaphore.release())
            task.add_done_callback(self._task_done)
            tasks.append(task)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _process_loop(self):
        """Continuously process messages from the queue with bounded concurrency."""
        while self._running:
            try:
                msg = await asyncio.wait_for(self._message_queue.get(), timeout=1.0)
                await self._task_semaphore.acquire()
                task = asyncio.create_task(self._process_message(msg))
                task.add_done_callback(lambda t: self._task_semaphore.release())
                task.add_done_callback(self._task_done)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                break

    @staticmethod
    def _task_done(task: asyncio.Task):
        if task.exception():
            logger.error(f"Task failed: {task.exception()}", exc_info=task.exception())

    async def _process_message(self, msg: dict):
        """Process a single message: save → AI analyze → dedup → pushover."""
        from src.logger import _LatencyTracker

        msg_id = msg["msg_id"]
        source = msg["source"]
        text = msg["text"]

        latency = _LatencyTracker(msg_id, source)
        latency.mark("received")

        # Step 1: Save message
        await self._storage.save_message(msg_id, source, text, msg.get("sender_id"))

        # Step 2: Gather context
        recent_msgs = await self._storage.get_recent_messages(limit=15)
        recent_alerts = await self._storage.get_recent_alerts(limit=10)

        # Step 3: AI Analysis
        try:
            result: AnalysisResult = await self._ai.analyze(
                new_message=text,
                source=source,
                recent_messages=recent_msgs,
                recent_alerts=recent_alerts,
            )
        except Exception as e:
            logger.error(f"AI analysis failed for msg {msg_id}: {e}")
            return

        latency.mark("ai_done")
        self._log.info(
            f"AI: {result.decision} ({result.confidence:.0%}) "
            f"| {result.event_type} {result.asset or '?'} "
            f"| {result.latency_ms:.0f}ms"
        )

        # Step 4: Fast dedup check (synchronous, no AI)
        dedup_action = "none"
        if result.decision == "ALERT" and result.dedup_key:
            dedup_action = self._dedup.check(
                new_key=result.dedup_key,
                asset=result.asset,
                event_type=result.event_type,
                summary=result.summary,
            )

            if dedup_action == "skip":
                self._log.info(f"Dedup skip: {result.dedup_key}")
                # Still save analysis record
                await self._storage.save_analysis(
                    msg_id=msg_id, source=source,
                    decision=result.decision, confidence=result.confidence,
                    event_type=result.event_type, asset=result.asset,
                    summary=result.summary, reason=result.reason,
                    dedup_action="skip", latency_ms=result.latency_ms,
                )
                return
            elif dedup_action == "update":
                self._log.info(f"Dedup update (re-alert): {result.dedup_key}")
            else:
                self._log.info(f"Dedup new: {result.dedup_key}")

        if result.decision != "ALERT":
            return

        # Step 5: Save analysis (non-blocking for Pushover)
        await self._storage.save_analysis(
            msg_id=msg_id, source=source,
            decision=result.decision, confidence=result.confidence,
            event_type=result.event_type, asset=result.asset,
            summary=result.summary, reason=result.reason,
            dedup_action=dedup_action,
            latency_ms=result.latency_ms,
        )

        # Step 6: Pushover (critical path)
        latency.mark("pushover_start")
        pushover_result = await self._pushover.send(
            asset=result.asset,
            event_type=result.event_type,
            summary=result.summary,
            reason=result.reason,
            confidence=result.confidence,
        )
        latency.mark("pushover_done")

        self._dedup.record_alert(result.dedup_key, result.asset, result.event_type, result.summary)

        # Save alert (non-blocking for shutdown)
        asyncio.create_task(self._storage.save_alert(
            dedup_key=result.dedup_key or "",
            asset=result.asset,
            event_type=result.event_type,
            summary=result.summary,
            pushover_response=str(pushover_result) if pushover_result else None,
        ))

        marks = latency._marks
        self._log.info(
            f"ALERT SENT | msg={msg_id} "
            f"| AI={result.latency_ms:.0f}ms "
            f"| Total={marks.get('pushover_done', 0):.0f}ms "
            f"| dedup={dedup_action}"
        )

    async def _shutdown_cleanup(self):
        """Drain queue and cleanup."""
        self._log.info("Draining remaining messages...")
        # Give queue 5 seconds to process remaining messages
        for _ in range(50):
            if self._message_queue.empty():
                break
            try:
                msg = self._message_queue.get_nowait()
                asyncio.create_task(self._process_message(msg))
            except asyncio.QueueEmpty:
                break
            await asyncio.sleep(0.1)

        await self._telegram.stop()
        await self._pushover.close()
        await self._storage.close()

    async def _shutdown(self):
        """Graceful shutdown."""
        self._log.info("Shutdown signal received...")
        self._running = False


def main():
    """CLI entry point."""
    config_path = sys.argv[1] if len(sys.argv) > 1 else "config.yaml"

    if not Path(config_path).is_absolute():
        script_dir = Path(__file__).resolve().parent
        config_path = (script_dir / config_path).resolve()

    app = CryptoAlertApp(str(config_path))
    try:
        asyncio.run(app.run())
    except KeyboardInterrupt:
        logger.info("Interrupted by user")


if __name__ == "__main__":
    main()


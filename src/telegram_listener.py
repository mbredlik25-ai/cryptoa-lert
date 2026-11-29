"""Crypto Opportunity Alert - Telegram Listener via Telethon."""

import asyncio
import logging
import time
from typing import Any

from telethon import TelegramClient, errors
from telethon.events import NewMessage
from telethon.tl.types import InputPeerChannel, InputPeerChat, User, Channel, Chat
from telethon.errors import SessionPasswordNeededError

from .config import TelegramConfig

logger = logging.getLogger("crypto_alert.telegram")


class TelegramListener:
    """Persistent MTProto connection to Telegram with async message queue."""

    def __init__(self, config: TelegramConfig):
        self._config = config
        self._client: TelegramClient | None = None
        self._queue: asyncio.Queue | None = None
        self._entities: list[Any] = []
        self._running = False
        self._handler = None
        self._storage: Any = None  # Set externally for shared connection

    @property
    def queue(self) -> asyncio.Queue:
        if self._queue is None:
            raise RuntimeError("Listener not started")
        return self._queue

    async def start(self, queue: asyncio.Queue, storage=None) -> list[dict]:
        """
        Start the Telegram client and return catch-up messages.

        Args:
            queue: The asyncio.Queue to push incoming messages to.
            storage: Optional shared Storage instance for catch-up.
        """
        self._queue = queue
        self._storage = storage
        self._running = True

        self._client = TelegramClient(
            str(self._config.session_name),
            int(self._config.api_id),
            self._config.api_hash,
            system_version="4.16.30-vxCUSTOM",
            device_model="CryptoAlert Bot",
            app_version="1.0",
        )

        # Register auto-reconnect
        @self._client.on(errors.RpcCallFailError)
        @self._client.on(errors.DisconnectionError)
        @self._client.on(errors.FloodWaitError)
        async def _on_disconnect(e):
            logger.warning(f"Telegram connection issue: {type(e).__name__}: {e}")
            if isinstance(e, errors.FloodWaitError):
                logger.warning(f"Flood wait: sleeping {e.seconds}s")
                await asyncio.sleep(e.seconds + 1)

        await self._client.connect()

        if not await self._client.is_user_authorized():
            logger.info("Session not authorized. Please log in.")
            phone = input("Phone number (with country code, e.g. +380xxxxxxxxx): ")
            await self._client.send_code_request(phone)
            code = input("Verification code: ")
            try:
                await self._client.sign_in(phone, code)
            except SessionPasswordNeededError:
                password = input("2FA password: ")
                await self._client.sign_in(password=password)
            logger.info("Authorization successful")

        # Resolve channels/groups
        self._entities = await self._resolve_entities()
        logger.info(f"Resolved {len(self._entities)} entities: "
                     f"{[getattr(e, 'title', str(e)) for e in self._entities]}")

        # Register handler for new messages
        self._handler = self._client.add_event_handler(
            self._on_new_message,
            NewMessage(chats=self._entities),
        )

        # Catch up missed messages
        catch_up = []
        if self._config.catch_up_on_start:
            for entity in self._entities:
                # Use shared storage if provided, otherwise create temp one
                if self._storage:
                    last_id = await self._storage.get_last_msg_id(self._entity_name(entity))
                    msgs = await self._fetch_history(entity, last_id)
                    catch_up.extend(msgs)

        logger.info(f"Telegram listener started. Queue size: {queue.qsize()}")
        return catch_up

    async def _resolve_entities(self) -> list[Any]:
        """Resolve channel/group usernames to Telethon entities."""
        entities = []
        for ch in self._config.channels:
            try:
                entity = await self._client.get_entity(ch)
                entities.append(entity)
                logger.info(f"Resolved: {ch} -> {type(entity).__name__}")
            except Exception as e:
                logger.error(f"Failed to resolve '{ch}': {e}")
        return entities

    @staticmethod
    def _entity_name(entity) -> str:
        if hasattr(entity, "username") and entity.username:
            return f"@{entity.username}"
        return str(getattr(entity, "id", "unknown"))

    async def _fetch_history(self, entity, last_msg_id: int | None) -> list[dict]:
        """Fetch recent history for catch-up."""
        msgs = []
        limit = self._config.catch_up_limit
        if last_msg_id:
            # Only fetch messages newer than last processed
            from telethon.tl.functions.messages import GetHistoryRequest
            from telethon.tl.types import InputMessagesFilterEmpty
            try:
                result = await self._client(GetHistoryRequest(
                    peer=entity,
                    offset_id=0,
                    offset_date=None,
                    add_offset=0,
                    limit=limit,
                    max_id=last_msg_id,
                    min_id=last_msg_id + 1,
                    hash=0,
                ))
                for m in result.messages:
                    msgs.append(self._format_message(m, entity))
            except Exception as e:
                logger.warning(f"Could not fetch history for {entity}: {e}")
        else:
            # First run — get last N messages
            try:
                async for m in self._client.iter_messages(entity, limit=limit):
                    if not m.text:
                        continue
                    msgs.append(self._format_message(m, entity))
            except Exception as e:
                logger.warning(f"Could not iterate messages for {entity}: {e}")

        logger.info(f"Catch-up from {self._entity_name(entity)}: {len(msgs)} messages")
        return msgs

    async def _on_new_message(self, event):
        """Handle new incoming message."""
        msg = event.message
        if not msg.text:
            return

        entity = await event.get_chat()
        source = self._entity_name(entity)

        data = {
            "msg_id": msg.id,
            "source": source,
            "text": msg.text,
            "sender_id": msg.sender_id,
            "date": msg.date,
        }

        try:
            self._queue.put_nowait(data)
        except asyncio.QueueFull:
            logger.warning(f"Queue full, dropping message {msg.id} from {source}")

    @staticmethod
    def _format_message(msg, entity) -> dict:
        return {
            "msg_id": msg.id,
            "source": getattr(entity, "username", None) or getattr(entity, "title", str(entity.id)),
            "text": msg.text or "",
            "sender_id": getattr(msg, "sender_id", None),
            "date": msg.date,
        }

    async def stop(self):
        """Stop the listener."""
        self._running = False
        if self._handler:
            try:
                self._client.remove_event_handler(self._handler)
            except Exception:
                pass
        if self._client and self._client.is_connected():
            await self._client.disconnect()
        logger.info("Telegram listener stopped")

    async def ping(self) -> bool:
        """Check if connection is alive."""
        if self._client and self._client.is_connected():
            return True
        return False

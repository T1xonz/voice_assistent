import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from uuid import uuid4

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramNotFound
from redis.exceptions import RedisError

from .storage import Storage

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 3


class Delivery:
    def __init__(
        self,
        store: Storage,
        send: Callable[[int, str], Awaitable[int]],
        clock: Callable[[], datetime],
    ) -> None:
        self.store, self.send, self.clock = store, send, clock
        self.consumer = f"bot-{uuid4().hex[:12]}"
        self.cursor = "0-0"

    async def schedule_due(self) -> int:
        return await self.store.move_due(self.clock())

    async def consume(self) -> int:
        self.cursor, pending = await self.store.claim(self.consumer, self.cursor)
        entries = pending or await self.store.read_new(self.consumer, block_ms=None)
        for entry, fields in entries:
            await self.deliver(entry, fields.get("id", ""), fields.get("delivery_id"))
        return len(entries)

    async def deliver(self, entry: str, reminder_id: str, delivery_id: str | None) -> None:
        async with self.store.delivery_lock(reminder_id):
            await self._deliver_locked(entry, reminder_id, delivery_id)

    async def _deliver_locked(self, entry: str, reminder_id: str, delivery_id: str | None) -> None:
        card = await self.store.card(reminder_id)
        if card is None or card.status != "queued" or card.delivery_id != delivery_id:
            await self.store.ack(entry)
            return
        if card.attempts >= MAX_ATTEMPTS:
            reason = "Все попытки использованы. Результат последней отправки неизвестен после сбоя."
            await self.store.finish(card, entry, {"status": "failed", "error": reason})
            return
        # Резервируем попытку до отправки на случай сбоя после ответа Telegram.
        attempt = await self.store.begin_attempt(card.id)
        try:
            message_id = await self.send(card.chat_id, f"Напоминание: {card.topic}")
        except Exception as exc:
            reason = f"Отправка в Telegram: {type(exc).__name__}: {exc}"[:300]
            log.warning("Сбой доставки %s, попытка %d (%s)", card.id, attempt, type(exc).__name__)
            permanent = isinstance(exc, (TelegramBadRequest, TelegramForbiddenError, TelegramNotFound))
            if permanent or attempt >= MAX_ATTEMPTS:
                await self.store.finish(card, entry, {"status": "failed", "error": reason})
            else:
                delay = max(5 * 2**(attempt - 1), getattr(exc, "retry_after", 0))
                retry_at = self.clock() + timedelta(seconds=delay)
                await self.store.finish(card, entry, {"status": "scheduled", "error": reason}, retry_at)
            return
        # A Redis failure after send must leave this entry pending for recovery.
        await self.store.finish(card, entry, {"status": "sent", "telegram_message_id": message_id})


async def run_loop(step: Callable[[], Awaitable[int]], stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            if await step():
                continue
        except RedisError as exc:
            log.warning("Redis временно недоступен: %s", type(exc).__name__)
        try:
            await asyncio.wait_for(stop.wait(), timeout=0.5)
        except TimeoutError:
            pass

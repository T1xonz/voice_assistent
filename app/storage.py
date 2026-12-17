import asyncio
import json
from contextlib import AsyncExitStack
from datetime import datetime
from uuid import uuid4
from weakref import WeakValueDictionary

from redis.asyncio import Redis
from redis.exceptions import ResponseError, WatchError

from .reminders import Draft, MessageRef, Receipt, Reminder, Turn


class Storage:
    group = "voice-delivery"

    def __init__(self, redis: Redis, prefix: str = "voice-lab") -> None:
        self.redis = redis
        self.prefix = prefix
        self.cards = f"{prefix}:card:"
        self.schedule = f"{prefix}:schedule"
        self.stream = f"{prefix}:ready"
        self._delivery_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    def delivery_lock(self, reminder_id: str) -> asyncio.Lock:
        # Edits, deletions and the single delivery worker share this process.
        return self._delivery_locks.setdefault(reminder_id, asyncio.Lock())

    def receipt_key(self, ref: MessageRef) -> str:
        return f"{self.prefix}:message:{ref.chat_id}:{ref.message_id}"

    def draft_key(self, ref: MessageRef) -> str:
        return f"{self.prefix}:draft:{ref.chat_id}:{ref.user_id}"

    def list_key(self, ref: MessageRef) -> str:
        return f"{self.prefix}:list:{ref.chat_id}:{ref.user_id}"

    def deletion_key(self, ref: MessageRef) -> str:
        return f"{self.prefix}:deletion:{ref.chat_id}:{ref.user_id}"

    def edit_key(self, ref: MessageRef) -> str:
        return f"{self.prefix}:edit:{ref.chat_id}:{ref.user_id}"

    async def receipt(self, ref: MessageRef) -> Receipt | None:
        raw = await self.redis.get(self.receipt_key(ref))
        return Receipt.model_validate_json(raw) if raw else None

    async def draft(self, ref: MessageRef) -> Draft | None:
        raw = await self.redis.get(self.draft_key(ref))
        return Draft.model_validate_json(raw) if raw else None

    async def commit(self, ref: MessageRef, turn: Turn) -> Receipt:
        key = self.receipt_key(ref)
        card = turn.reminder
        reply = Receipt(text=turn.text, reminder_id=card.id if card else None)
        while True:
            async with self.redis.pipeline(transaction=True) as tx:
                try:
                    await tx.watch(key)
                    previous = await tx.get(key)
                    if previous:
                        return Receipt.model_validate_json(previous)
                    tx.multi()
                    if card:
                        tx.hset(self.cards + card.id, mapping=card.model_dump(mode="json", exclude_none=True))
                        if card.due_utc:
                            tx.zadd(self.schedule, {card.id: card.due_utc.timestamp()})
                    if turn.draft:
                        tx.set(self.draft_key(ref), turn.draft.model_dump_json())
                    else:
                        tx.delete(self.draft_key(ref))
                    tx.set(key, reply.model_dump_json())
                    await tx.execute()
                    return reply
                except WatchError:
                    continue

    async def card(self, reminder_id: str) -> Reminder | None:
        fields = await self.redis.hgetall(self.cards + reminder_id)
        return Reminder.model_validate(fields) if fields else None

    async def reminders_for(self, ref: MessageRef) -> list[Reminder]:
        # Existing cards can be listed without rebuilding Redis indexes.
        reminders: dict[str, Reminder] = {}
        cursor = 0
        while True:
            cursor, keys = await self.redis.scan(cursor, match=f"{self.cards}*", count=128)
            if keys:
                async with self.redis.pipeline(transaction=False) as batch:
                    for key in keys:
                        batch.hgetall(key)
                    for fields in await batch.execute():
                        if fields.get("chat_id") == str(ref.chat_id) and fields.get("user_id") == str(ref.user_id):
                            card = Reminder.model_validate(fields)
                            reminders[card.id] = card
            if cursor == 0:
                return sorted(
                    reminders.values(),
                    key=lambda card: (card.status in ("sent", "failed"), card.start_utc is None, card.start_utc, card.id),
                )

    async def remember_list(self, ref: MessageRef, cards: list[Reminder]) -> None:
        await self.redis.set(self.list_key(ref), json.dumps([card.id for card in cards]))

    async def listed_ids(self, ref: MessageRef) -> list[str]:
        raw = await self.redis.get(self.list_key(ref))
        return json.loads(raw) if raw else []

    async def search_numbers(self, ref: MessageRef, cards: list[Reminder]) -> dict[str, int]:
        # Keep the positions from the last full list, including gaps left by deletions.
        ids = await self.listed_ids(ref)
        known = set(ids)
        additions = [card.id for card in cards if card.id not in known]
        if additions:
            ids.extend(additions)
            await self.redis.set(self.list_key(ref), json.dumps(ids))
        return {key: number for number, key in enumerate(ids, 1)}

    async def request_edit(self, ref: MessageRef, reminder_id: str, field: str, prompt: str) -> None:
        async with self.redis.pipeline(transaction=True) as tx:
            tx.set(self.edit_key(ref), json.dumps([reminder_id, field]), ex=120)
            tx.set(self.receipt_key(ref), Receipt(text=prompt).model_dump_json())
            await tx.execute()

    async def pending_edit(self, ref: MessageRef) -> tuple[str, str] | None:
        raw = await self.redis.get(self.edit_key(ref))
        if not raw:
            return None
        reminder_id, field = json.loads(raw)
        return reminder_id, field

    async def cancel_edit(self, ref: MessageRef) -> None:
        await self.redis.delete(self.edit_key(ref))

    def write_edit(self, tx, card: Reminder, reschedule: bool) -> None:
        # Metadata-only edits must not overwrite a concurrent scheduler transition.
        key = self.cards + card.id
        tx.hset(key, mapping={"topic": card.topic, "task_status": card.task_status})
        if card.end_time:
            tx.hset(key, "end_time", card.end_time.isoformat())
        else:
            tx.hdel(key, "end_time")
        if not reschedule:
            return
        tx.hset(key, "lead_seconds", card.lead_seconds)
        tx.hdel(key, "delivery_id", "error", "telegram_message_id", "task_date", "due_utc")
        if card.due_utc:
            tx.hset(key, mapping={"due_utc": card.due_utc.isoformat(), "status": "scheduled", "attempts": 0})
            tx.zadd(self.schedule, {card.id: card.due_utc.timestamp()})
        else:
            tx.hset(key, mapping={"status": "unscheduled", "attempts": 0})
            if card.task_date:
                tx.hset(key, "task_date", card.task_date.isoformat())
            tx.zrem(self.schedule, card.id)

    async def save_edit(self, ref: MessageRef, card: Reminder, reschedule: bool, answer: str) -> None:
        # The caller holds delivery_lock from the ownership check through this transaction.
        receipt = Receipt(text=answer, reminder_id=card.id).model_dump_json()
        original = MessageRef(ref.chat_id, ref.user_id, card.message_id, ref.sent_at)
        async with self.redis.pipeline(transaction=True) as tx:
            self.write_edit(tx, card, reschedule)
            tx.set(self.receipt_key(original), receipt)
            tx.set(self.receipt_key(ref), receipt)
            tx.delete(self.edit_key(ref), self.deletion_key(ref))
            await tx.execute()

    async def request_deletion(self, ref: MessageRef, ids: list[str], prompt: str) -> None:
        async with self.redis.pipeline(transaction=True) as tx:
            tx.set(self.deletion_key(ref), json.dumps(ids), ex=120)
            tx.set(self.receipt_key(ref), Receipt(text="Эта команда удаления уже обработана.").model_dump_json())
            await tx.execute()

    async def pending_deletion(self, ref: MessageRef) -> list[str]:
        raw = await self.redis.get(self.deletion_key(ref))
        return json.loads(raw) if raw else []

    async def cancel_deletion(self, ref: MessageRef) -> None:
        await self.redis.delete(self.deletion_key(ref))

    async def delete_reminders(self, ref: MessageRef, ids: list[str]) -> str:
        ids = sorted(set(ids))
        if not ids:
            return "Нет напоминаний для удаления."
        async with AsyncExitStack() as locks:
            for reminder_id in ids:
                await locks.enter_async_context(self.delivery_lock(reminder_id))
            previous = await self.receipt(ref)
            if previous:
                return previous.text
            async with self.redis.pipeline(transaction=False) as batch:
                for reminder_id in ids:
                    batch.hgetall(self.cards + reminder_id)
                rows = await batch.execute()
            for reminder_id, fields in zip(ids, rows, strict=True):
                if (
                    fields.get("id") != reminder_id
                    or fields.get("chat_id") != str(ref.chat_id)
                    or fields.get("user_id") != str(ref.user_id)
                ):
                    return "Список изменился. Открой /reminders и проверь номера."

            if len(ids) == 1:
                answer = f"Удалено напоминание «{rows[0]['topic']}»."
            else:
                answer = f"Удалено напоминаний: {len(ids)}."
            removed = Receipt(text="Это напоминание уже удалено.").model_dump_json()
            async with self.redis.pipeline(transaction=True) as tx:
                tx.zrem(self.schedule, *ids)
                tx.delete(*(self.cards + reminder_id for reminder_id in ids))
                for fields in rows:
                    original = MessageRef(ref.chat_id, ref.user_id, int(fields["message_id"]), ref.sent_at)
                    tx.set(self.receipt_key(original), removed)
                tx.delete(self.deletion_key(ref))
                tx.set(self.receipt_key(ref), Receipt(text=answer).model_dump_json())
                await tx.execute()
            return answer

    async def ensure_group(self) -> None:
        try:
            await self.redis.xgroup_create(self.stream, self.group, id="0-0", mkstream=True)
        except ResponseError as exc:
            if not str(exc).startswith("BUSYGROUP"):
                raise

    async def move_due(self, now: datetime) -> int:
        async with self.redis.pipeline(transaction=True) as tx:
            try:
                await tx.watch(self.schedule)
                due = await tx.zrangebyscore(self.schedule, "-inf", now.timestamp(), start=0, num=64)
                if not due:
                    return 0
                tx.multi()
                for reminder_id in due:
                    delivery_id = uuid4().hex
                    tx.xadd(self.stream, {"id": reminder_id, "delivery_id": delivery_id})
                    tx.hset(
                        self.cards + reminder_id, mapping={"status": "queued", "delivery_id": delivery_id}
                    )
                tx.zrem(self.schedule, *due)
                await tx.execute()
                return len(due)
            except WatchError:
                # Another transaction changed the schedule. The next tick reads fresh scores.
                return 0

    async def claim(self, consumer: str, cursor: str):
        # Exactly one process/worker. On restart its predecessor can no longer be sending.
        result = await self.redis.xautoclaim(self.stream, self.group, consumer, 0, cursor, count=16)
        return result[0], result[1]

    async def read_new(self, consumer: str, block_ms: int | None):
        rows = await self.redis.xreadgroup(self.group, consumer, {self.stream: ">"}, count=16, block=block_ms)
        return rows[0][1] if rows else []

    async def ack(self, entry: str) -> None:
        await self.redis.xack(self.stream, self.group, entry)

    async def begin_attempt(self, reminder_id: str) -> int:
        return await self.redis.hincrby(self.cards + reminder_id, "attempts", 1)

    async def finish(
        self, card: Reminder, entry: str, fields: dict, retry_at: datetime | None = None
    ) -> None:
        async with self.redis.pipeline(transaction=True) as tx:
            tx.hset(self.cards + card.id, mapping=fields)
            if retry_at is not None:
                tx.zadd(self.schedule, {card.id: retry_at.timestamp()})
            if fields["status"] == "sent":
                tx.hdel(self.cards + card.id, "error")
            tx.xack(self.stream, self.group, entry)
            await tx.execute()

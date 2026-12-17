from __future__ import annotations

import asyncio
import io
import logging
import re
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from aiogram.exceptions import TelegramAPIError
from pydantic import ValidationError
from redis.exceptions import RedisError

from .deletion import handle_deletion
from .editing import handle_edit
from .reminders import MessageRef, Reminder, Turn, decide, draft_control
from .search import matching_cards, search_request
from .speech import Speech
from .storage import Storage
from .understanding import Understanding

if TYPE_CHECKING:
    from aiogram import Bot, Router
    from aiogram.types import Message

log = logging.getLogger(__name__)
HELP = (
    "Напиши или надиктуй, о чём и когда напомнить. Например, «напомни через полчаса позвонить в деканат».\n"
    "Чтобы открыть список, напиши «Пришли все напоминания» или /reminders.\n"
    "Для поиска скажи «Найди напоминание по зачёту по истории».\n"
    "Чтобы изменить запись, напиши «Измени 2» или «Перенеси 2 на завтра в 18:30».\n"
    "Для удаления укажи номера из списка, например «Удали 2» или «Удали 1, 3–5»."
)
PROCESSING = "Обрабатываем запрос…"
BUSY = "Сейчас обрабатывается другой запрос"
LIST_REQUEST = re.compile(
    r"/reminders(?:@[a-z0-9_]+)?|"
    r"(?:(?:пришли|покажи|выведи|отправь|дай|перечисли|можно) (?:мне )?)?"
    r"(?:(?:все|мои|моих|список) )*напоминани[яй]|"
    r"какие (?:у меня |мои )?(?:есть |запланированы )?напоминания(?: у меня(?: есть)?| запланированы)?"
)
STATUS_ICON = {"unscheduled": "📋", "scheduled": "🕒", "queued": "🕒", "sent": "✅", "failed": "❌"}


def reminder_list(
    cards: list[Reminder], zone: ZoneInfo, numbers: dict[str, int] | None = None
) -> list[str]:
    if not cards:
        return ["У тебя пока нет сохранённых напоминаний."]

    heading = f"Твои напоминания ({zone.key})" if numbers is None else f"Найдено: {len(cards)} ({zone.key})"
    messages = []
    page = heading
    for position, card in enumerate(cards, start=1):
        number = numbers[card.id] if numbers is not None else position
        stamp = card.stamp(zone)
        topic = " ".join(card.topic.split())
        line = f"\n{number}. {STATUS_ICON[card.status]} {stamp} — {topic}"
        # Keep each message under Telegram's limit even with characters that take two UTF-16 units.
        if len(page) + len(line) > 2000:
            messages.append(page)
            page = heading
        page += line
    example = numbers[cards[0].id] if numbers is not None else 1
    messages.append(page + f"\n\nДля изменения напиши «Измени {example}», для удаления — «Удали {example}».")
    return messages


class Dialog:
    def __init__(
        self,
        store: Storage,
        understanding: Understanding,
        speech: Speech,
        zone: ZoneInfo,
        clock: Callable[[], datetime],
    ) -> None:
        self.store, self.understanding, self.speech = store, understanding, speech
        self.zone, self.clock = zone, clock
        self.active: dict[tuple[int, int], asyncio.Event] = {}

    async def handle(self, message: Message, bot: Bot, *, show_help: bool = False) -> None:
        if message.from_user is None:
            return
        ref = MessageRef(message.chat.id, message.from_user.id, message.message_id, message.date)
        key = (ref.chat_id, ref.user_id)
        if key in self.active:
            await message.answer(BUSY)
            return

        self.active[key] = asyncio.Event()
        try:
            if show_help:
                await message.answer(HELP)
                return

            progress = None
            try:
                previous = await self.store.receipt(ref)
                if previous:
                    await message.answer(previous.text)
                    return
                try:
                    progress = await message.answer(PROCESSING)
                except TelegramAPIError as exc:
                    log.warning("Не удалось отправить статус обработки: %s", type(exc).__name__)
                answer = await self._reply(message, bot, ref)
            except RedisError:
                log.warning("Хранилище недоступно при обработке сообщения")
                answer = "Хранилище напоминаний сейчас недоступно. Повтори просьбу чуть позже."
            finally:
                if progress is not None:
                    try:
                        await progress.delete()
                    except TelegramAPIError as exc:
                        log.warning("Не удалось удалить статус обработки: %s", type(exc).__name__)
            for part in [answer] if isinstance(answer, str) else answer:
                await message.answer(part)
        finally:
            self.active.pop(key).set()

    async def wait_until_idle(self) -> None:
        # Polling has stopped. Let the active requests finish before closing the clients.
        await asyncio.gather(*(done.wait() for done in self.active.values()))

    async def _reply(self, message: Message, bot: Bot, ref: MessageRef) -> str | list[str]:
        log.info("stage=received kind=%s", "voice" if message.voice else "text")
        text = message.text
        if message.voice:
            try:
                with io.BytesIO() as data:
                    await bot.download(message.voice, destination=data)
                    text = await self.speech.transcribe(data.getvalue())
            except Exception as exc:
                log.warning("Ошибка распознавания: %s", type(exc).__name__)
                text = None
        if not text or not text.strip():
            return "Не удалось разобрать речь. Повтори голосовое сообщение или напиши текстом."

        request = re.sub(r"\bпожалуйста\b", "", text.casefold().replace("ё", "е"))
        request = " ".join(request.replace(",", " ").split()).rstrip(".!?")
        if LIST_REQUEST.fullmatch(request):
            cards = await self.store.reminders_for(ref)
            await self.store.remember_list(ref, cards)
            return reminder_list(cards, self.zone)

        query = search_request(request)
        if query is not None:
            if not query:
                return "Что найти? Например, «Найди напоминание по зачёту по истории»."
            cards = await self.store.reminders_for(ref)
            matches = matching_cards(cards, query)
            if not matches:
                return "По этой теме напоминаний нет. Попробуй другие слова или открой /reminders."
            numbers = await self.store.search_numbers(ref, cards)
            return reminder_list(matches, self.zone, numbers)

        pending = await self.store.draft(ref)
        control = draft_control(request, pending) if pending else None
        if control and not await self.store.pending_edit(ref) and not await self.store.pending_deletion(ref):
            turn = control if isinstance(control, Turn) else decide(
                None, text, ref, pending, self.clock(), self.zone, control
            )
            return await self._commit(ref, turn)

        deletion = await handle_deletion(request, ref, self.store, self.zone)
        if deletion is not None:
            await self.store.cancel_edit(ref)
            return deletion

        edit = await handle_edit(text, ref, self.store, self.zone, self.clock())
        if edit is not None:
            return edit

        parsed = None
        try:
            fields = pending.model_dump(mode="json") if pending else None
            log.info("stage=gigachat pending=%s", bool(fields))
            parsed = await self.understanding.parse(text, ref.sent_at, self.zone, fields)
            log.info("stage=intent outcome=%s type=%s", parsed.outcome, parsed.event_type)
        except ValidationError as exc:
            errors = exc.errors(include_input=False, include_context=False)
            log.warning("stage=validation errors=%s", ",".join(err["type"] for err in errors))
            if any(err["loc"] in (("chat_id",), ("user_id",)) for err in errors):
                # Не принимаем попытку переадресовать чужому получателю.
                return "Не удалось разобрать просьбу с указанием получателя. Повтори просьбу для этого чата."
        except Exception as exc:
            log.warning("stage=gigachat error=%s", type(exc).__name__)
        turn = decide(parsed, text, ref, pending, self.clock(), self.zone)
        return await self._commit(ref, turn)

    async def _commit(self, ref: MessageRef, turn: Turn) -> str:
        action = "create" if turn.reminder else "clarify" if turn.draft else "reply"
        log.info("stage=decision action=%s", action)
        receipt = await self.store.commit(ref, turn)
        log.info("stage=committed saved=%s", bool(receipt.reminder_id))
        return receipt.text


def make_router(dialog: Dialog) -> Router:
    from aiogram import F, Router
    from aiogram.enums import ChatType
    from aiogram.filters import CommandStart

    router = Router()
    router.message.filter(F.chat.type == ChatType.PRIVATE)

    @router.message(CommandStart())
    async def start(message: Message, bot: Bot) -> None:
        await dialog.handle(message, bot, show_help=True)

    router.message.register(dialog.handle, F.text | F.voice)
    return router


async def send_reminder(bot: Bot, chat_id: int, text: str) -> int:
    sent = await bot.send_message(chat_id=chat_id, text=text)
    return sent.message_id

import asyncio
import json
from datetime import UTC, datetime, timedelta
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from redis.exceptions import ConnectionError

from app.bot import BUSY, PROCESSING, Dialog, reminder_list
from app.delivery import Delivery
from app.reminders import Draft, MessageRef, Reminder, Turn, decide
from app.understanding import Extraction, Understanding

MOSCOW = ZoneInfo("Europe/Moscow")


def model_answer(**fields):
    call = SimpleNamespace(name="extract_reminder", arguments=fields)
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(function_call=call))])


class Chat:
    def __init__(self, store, clock):
        self.store, self.clock = store, clock
        self.sdk, self.speech, self.telegram = AsyncMock(), AsyncMock(), AsyncMock()
        self.dialog = Dialog(store, Understanding(self.sdk), self.speech, MOSCOW, clock)

        async def download(voice, destination):
            assert voice.file_id == "file-1"
            destination.write(b"telegram voice bytes")

        self.telegram.download.side_effect = download

    def message(self, text, number=1, *, voice=False, chat=42, user=42, sent_at=None):
        return SimpleNamespace(
            chat=SimpleNamespace(id=chat),
            from_user=SimpleNamespace(id=user),
            message_id=number,
            date=sent_at or self.clock(),
            text=None if voice else text,
            voice=SimpleNamespace(file_id="file-1") if voice else None,
            answer=AsyncMock(return_value=SimpleNamespace(delete=AsyncMock())),
        )

    async def say(self, text, fields, number=1, *, voice=False, chat=42, user=42, sent_at=None):
        self.sdk.achat.return_value = model_answer(**fields)
        msg = self.message(text, number, voice=voice, chat=chat, user=user, sent_at=sent_at)
        self.speech.transcribe.return_value = text
        await self.dialog.handle(msg, self.telegram)
        replies = [call.args[0] for call in msg.answer.await_args_list]
        assert replies[:-1] in ([], [PROCESSING])
        assert msg.answer.return_value.delete.await_count == int(replies[0] == PROCESSING)
        ref = MessageRef(chat, user, number, msg.date)
        return msg.answer.await_args.args[0], ref

    def last_model_input(self):
        request = self.sdk.achat.await_args.args[0]
        assert request.function_call.name == "extract_reminder"
        return json.loads(request.messages[-1].content)


@pytest.fixture
def chat(store, clock):
    return Chat(store, clock)


@pytest.mark.parametrize("voice", [False, True], ids=["text", "voice"])
async def test_request_to_text_delivery_and_duplicate_update(chat, clock, voice):
    text = "Напомни через полчаса позвонить в деканат"
    fields = dict(
        outcome="create", topic="позвонить в деканат", after_seconds=3000 if voice else 1800, time_words="через полчаса"
    )
    answer, ref = await chat.say(text, fields, voice=voice)
    assert answer == "Хорошо, напомню сегодня, 03.12.2026, в 14:30 по Москве — позвонить в деканат."
    assert chat.last_model_input() == {
        "text": text,
        "message_time": "2026-12-03T14:00:00+03:00",
        "timezone": "Europe/Moscow",
        "pending": None,
    }
    receipt = await chat.store.receipt(ref)
    assert receipt.reminder_id
    card = await chat.store.card(receipt.reminder_id)
    assert (card.chat_id, card.user_id, card.message_id) == (42, 42, 1)
    assert card.due_utc.isoformat() == "2026-12-03T11:30:00+00:00"
    assert card.status == "scheduled"
    replay, _ = await chat.say(text, fields, voice=voice, sent_at=ref.sent_at)
    assert replay == answer and await chat.store.receipt(ref) == receipt
    assert chat.sdk.achat.await_count == 1
    assert chat.speech.transcribe.await_count == chat.telegram.download.await_count == int(voice)
    if voice:
        chat.speech.transcribe.assert_awaited_once_with(b"telegram voice bytes")

    send = AsyncMock(return_value=911)
    worker = Delivery(chat.store, send, clock)
    chat.sdk.achat.side_effect = OSError("GigaChat offline")
    assert await worker.schedule_due() == 0
    clock.advance(minutes=30)
    assert await worker.schedule_due() == await worker.consume() == 1
    send.assert_awaited_once_with(42, "Напоминание: позвонить в деканат")
    assert (await chat.store.card(card.id)).telegram_message_id == 911


async def test_twenty_minutes_across_midnight_uses_message_timestamp(chat, clock):
    sent = clock.now.replace(hour=23, minute=50)
    clock.now = sent + timedelta(minutes=3)  # задержка получения update
    _, ref = await chat.say(
        "Напомни через 20 минут выключить духовку",
        dict(
            outcome="create",
            topic="выключить духовку",
            after_seconds=1200,
            time_words="через 20 минут",
        ),
        sent_at=sent.astimezone(UTC),
    )
    card = await chat.store.card((await chat.store.receipt(ref)).reminder_id)
    assert card.due_utc.astimezone(MOSCOW).isoformat() == "2026-12-04T00:10:00+03:00"


@pytest.mark.parametrize(
    ("speech_text", "model_fields", "expected"),
    [
        ("Напомни завтра в 8:30 утра сдать отчёт.", {"at": "8:30 утра"}, "04.12.2026, в 08:30"),
        ("Напомни завтра в восемь тридцать утра сдать отчёт.", {}, "04.12.2026, в 08:30"),
        (
            "Напомни в восемнадцать тридцать сдать отчёт.",
            {"day": "2026-12-05", "day_words": "восемнадцать тридцать", "at": "18:00", "time_words": "18:00"},
            "03.12.2026, в 18:30",
        ),
        ("Напомни в 18.30 сдать отчёт.", {}, "03.12.2026, в 18:30"),
        ("Напомни 7 декабря в шесть вечера сдать отчёт.", {}, "07.12.2026 в 18:00"),
        ("Напомни седьмого декабря в шесть часов вечера сдать отчёт.", {}, "07.12.2026 в 18:00"),
        ("Напомни завтра в половине девятого утра сдать отчёт.", {}, "04.12.2026, в 08:30"),
        ("Напомни завтра вечером в шесть сдать отчёт.", {}, "04.12.2026, в 18:00"),
        ("Напомни в пятницу в шесть вечера сдать отчёт.", {}, "04.12.2026, в 18:00"),
        ("Напомни через двадцать минут сдать отчёт.", {}, "03.12.2026, в 14:20"),
    ],
)
async def test_voice_recovers_clear_dates_and_times_from_transcription(chat, clock, speech_text, model_fields, expected):
    clock.now = clock.now.replace(hour=7 if "завтра" in speech_text else 14)
    answer, ref = await chat.say(
        speech_text, dict(outcome="clarify", topic="сдать отчёт", **model_fields), voice=True
    )
    assert expected in answer
    assert (await chat.store.receipt(ref)).reminder_id


@pytest.mark.parametrize(
    ("phrase", "expected_question"),
    [
        ("Напомни сдать отчёт", "На какой день и во сколько напомнить?"),
        ("Напомни 05.12 сдать отчёт", "Во сколько послезавтра напомнить?"),
        ("Напомни в восемь утра сдать отчёт", "Указанный срок уже прошёл."),
    ],
)
async def test_voice_asks_about_incomplete_or_past_deadlines(chat, phrase, expected_question):
    answer, ref = await chat.say(phrase, dict(outcome="clarify", topic="сдать отчёт"), voice=True)
    assert answer.startswith(expected_question)
    assert (await chat.store.receipt(ref)).reminder_id is None


async def test_tomorrow_then_half_past_eight_after_midnight(chat, clock, open_store):
    clock.now = clock.now.replace(hour=23, minute=50)
    answer, ref = await chat.say(
        "Напомни завтра сдать отчёт", dict(outcome="clarify", topic="сдать отчёт", day="завтра")
    )
    assert answer == "Во сколько завтра напомнить?"
    assert (await chat.store.draft(ref)).day.isoformat() == "2026-12-04"
    clock.advance(minutes=15)
    fresh = Chat(await open_store(), clock)
    answer, ref = await fresh.say(
        "в половине девятого утра",
        dict(
            outcome="create",
            continuation=True,
            at="08:30",
            time_words="в половине девятого утра",
            day="завтра",  # модель повторила поле из контекста
        ),
        2,
    )
    assert fresh.last_model_input()["pending"]["day"] == "2026-12-04"
    assert "сегодня, 04.12.2026, в 08:30" in answer and "сдать отчёт" in answer
    assert await fresh.store.draft(ref) is None


async def test_missing_topic_preserves_original_interval(chat, clock):
    clock.now = clock.now.replace(hour=23, minute=40)
    question, _ = await chat.say(
        "Напомни через час", dict(outcome="clarify", after_seconds=3600, time_words="через час")
    )
    assert question == "О чём напомнить?"
    clock.advance(minutes=30)
    answer, _ = await chat.say(
        "позвонить маме", dict(outcome="create", continuation=True, topic="позвонить маме"), 2
    )
    assert "04.12.2026, в 00:40 по Москве — позвонить маме" in answer


@pytest.mark.parametrize("parsed", [
    dict(outcome="clarify"),
    dict(outcome="create", at="18:00", time_words="вечером"),
])
async def test_vague_evening_cannot_supply_a_clock(chat, parsed):
    answer, ref = await chat.say(
        "Напомни вечером сдать отчёт",
        dict(topic="сдать отчёт", **parsed),
    )
    assert (await chat.store.draft(ref)).due_utc is None
    assert (await chat.store.receipt(ref)).reminder_id is None
    assert answer == "Во сколько вечером напомнить?"
    confirmation, _ = await chat.say(
        "в восемь", dict(outcome="create", continuation=True, at="20:00", time_words="в восемь"), 2
    )
    assert chat.last_model_input()["pending"]["day_part"] == "вечером"
    assert "в 20:00 по Москве — сдать отчёт" in confirmation


@pytest.mark.parametrize("quote", ["на 5 декабря вечером", "на 5", "5"])
async def test_calendar_number_is_not_a_clock(chat, quote):
    question, ref = await chat.say(
        "Напомни на 5 декабря вечером сдать отчёт",
        dict(outcome="create", topic="сдать отчёт", day="2026-12-05", at="18:00", time_words=quote),
    )
    assert question.startswith("Во сколько послезавтра")
    draft = await chat.store.draft(ref)
    assert draft.day.isoformat() == "2026-12-05" and draft.due_utc is None
    answer, _ = await chat.say(
        "в восемь вечера",
        dict(outcome="create", continuation=True, at="20:00", time_words="в восемь вечера"),
        2,
    )
    assert "05.12.2026, в 20:00 по Москве — сдать отчёт" in answer


@pytest.mark.parametrize(
    ("reply", "day", "day_words", "expected"),
    [
        ("сдать отчёт", "2026-12-05", None, "04.12.2026"),
        ("лучше 5 декабря, сдать отчёт", "2026-12-05", "5 декабря", "05.12.2026"),
    ],
)
async def test_topic_reply_keeps_hour_and_only_changes_date_if_named(
    chat, clock, reply, day, day_words, expected
):
    clock.now = clock.now.replace(hour=23, minute=50)
    question, _ = await chat.say(
        "Напомни завтра в 08:30", dict(outcome="clarify", day="завтра", at="08:30", time_words="в 08:30")
    )
    assert question == "О чём напомнить?"
    clock.advance(minutes=20)
    answer, _ = await chat.say(
        reply, dict(outcome="create", continuation=True, day=day, day_words=day_words, topic="сдать отчёт"), 2
    )
    assert f"{expected}, в 08:30 по Москве — сдать отчёт" in answer


async def test_replaying_old_question_does_not_reopen_completed_dialog(chat):
    first = {"outcome": "clarify", "day": "завтра", "topic": "сдать отчёт"}
    question, _ = await chat.say("Напомни завтра сдать отчёт", first)
    _, completed = await chat.say(
        "в 9:15",
        {
            "outcome": "create",
            "continuation": True,
            "at": "09:15",
            "time_words": "9:15",
        },
        2,
    )
    assert (await chat.store.receipt(completed)).reminder_id
    replay, old = await chat.say("Напомни завтра сдать отчёт", first)
    assert replay == question and await chat.store.draft(old) is None
    assert chat.sdk.achat.await_count == 2


async def test_expired_time_keeps_topic_for_a_new_deadline(chat, clock):
    await chat.say(
        "Напомни через минуту", dict(outcome="clarify", after_seconds=60, time_words="через минуту")
    )
    clock.advance(minutes=2)
    answer, ref = await chat.say(
        "выключить плиту", dict(outcome="create", continuation=True, topic="выключить плиту"), 2
    )
    assert "уже прошёл" in answer
    assert (await chat.store.draft(ref)).topic == "выключить плиту"
    answer, _ = await chat.say(
        "через пять минут",
        dict(
            outcome="create",
            continuation=True,
            after_seconds=300,
            time_words="через пять минут",
        ),
        3,
    )
    assert "14:07" in answer and "выключить плиту" in answer


async def test_pending_is_per_chat_and_user_and_other_intent_preserves_it(chat):
    _, ref = await chat.say(
        "Напомни завтра сдать отчёт", dict(outcome="clarify", topic="сдать отчёт", day="завтра")
    )
    for chat_id, user_id in [(42, 77), (77, 42)]:
        await chat.say("привет", dict(outcome="other"), 2 + user_id, chat=chat_id, user=user_id)
        assert chat.last_model_input()["pending"] is None
    await chat.say("кто ты?", dict(outcome="other"), 3)
    assert (await chat.store.draft(ref)).topic == "сдать отчёт"
    await chat.say(
        "Напомни через час забрать книги",
        dict(
            outcome="create",
            topic="забрать книги",
            after_seconds=3600,
            time_words="через час",
        ),
        4,
    )
    assert await chat.store.draft(ref) is None


async def test_asr_failure_and_invalid_model_answer_are_retryable(chat):
    chat.speech.transcribe.side_effect = ValueError("тишина")
    answer, ref = await chat.say("", {}, voice=True)
    assert "напиши текстом" in answer
    chat.sdk.achat.assert_not_awaited()
    assert await chat.store.receipt(ref) is None
    answer, ref = await chat.say(
        "Напомни завтра сдать отчёт",
        dict(
            outcome="create",
            topic="отчёт",
            at="28:75",
            chat_id=999,
        ),
    )
    assert "Не удалось разобрать просьбу" in answer
    assert await chat.store.receipt(ref) is None


async def test_storage_error_never_confirms_creation(chat, monkeypatch):
    monkeypatch.setattr(chat.store, "commit", AsyncMock(side_effect=ConnectionError()))
    answer, ref = await chat.say(
        "через час позвонить",
        dict(
            outcome="create",
            topic="позвонить",
            after_seconds=3600,
            time_words="через час",
        ),
    )
    assert "Хорошо" not in answer and await chat.store.receipt(ref) is None


@pytest.mark.parametrize("first_voice", [False, True])
async def test_rejects_voice_and_text_while_a_request_is_running(chat, first_voice):
    started, release = asyncio.Event(), asyncio.Event()

    async def slow_asr(_):
        started.set()
        await release.wait()
        return "привет"

    async def slow_model(request):
        if json.loads(request.messages[-1].content)["text"] == "Первый запрос":
            started.set()
            await release.wait()
        return model_answer(outcome="other")

    if first_voice:
        chat.speech.transcribe.side_effect = slow_asr
    else:
        chat.sdk.achat.side_effect = slow_model
    chat.sdk.achat.return_value = model_answer(outcome="other")
    first = chat.message("Первый запрос", voice=first_voice)
    waiting = asyncio.create_task(chat.dialog.handle(first, chat.telegram))
    try:
        await asyncio.wait_for(started.wait(), 2)
        first.answer.assert_awaited_once_with(PROCESSING)
        first.answer.return_value.delete.assert_not_awaited()
        for number, voice in [(2, True), (3, False)]:
            ignored = chat.message("Ещё один запрос", number, voice=voice)
            await asyncio.wait_for(chat.dialog.handle(ignored, chat.telegram), 2)
            ignored.answer.assert_awaited_once_with(BUSY)
        assert chat.telegram.download.await_count == int(first_voice)
        assert chat.sdk.achat.await_count == int(not first_voice)
        answer, _ = await asyncio.wait_for(chat.say("Привет", dict(outcome="other"), chat=75, user=75), 2)
        assert "разовые напоминания" in answer
    finally:
        release.set()
        await waiting
    assert "разовые напоминания" in first.answer.await_args.args[0]
    first.answer.return_value.delete.assert_awaited_once()
    assert chat.telegram.download.await_count == int(first_voice)
    answer, _ = await chat.say("Привет", dict(outcome="other"), number=2, voice=True)
    assert "разовые напоминания" in answer
    assert chat.telegram.download.await_count == 1 + int(first_voice)


def test_custom_timezone_and_dst_gap():
    zone = ZoneInfo("Europe/Berlin")
    now = datetime(2026, 3, 28, 12, tzinfo=zone)
    ref = MessageRef(5, 5, 1, now)
    fields = Extraction(outcome="create", topic="позвонить", day="завтра", at="02:30", time_words="02:30")
    turn = decide(fields, "завтра в 02:30 позвонить", ref, None, now, zone)
    assert turn.reminder is None and "другую дату" in turn.text
    fields.at, fields.time_words = "10:00", "10:00"
    turn = decide(fields, "завтра в 10:00 позвонить", ref, None, now, zone)
    assert turn.reminder.due_utc == datetime(2026, 3, 29, 8, tzinfo=UTC)
    assert "Europe/Berlin" in turn.text


async def test_aiogram_routes_private_updates_and_sends_a_text_reminder(chat):
    from aiogram import Bot, Dispatcher
    from aiogram.methods import DeleteMessage, SendMessage
    from aiogram.types import Message, Update

    from app.bot import make_router, send_reminder

    async def respond(bot, method, **kwargs):
        if isinstance(method, DeleteMessage):
            return True
        return Message.model_validate(
            {"message_id": 909, "date": chat.clock(), "chat": {"id": method.chat_id, "type": "private"}},
            context={"bot": bot},
        )

    session = AsyncMock(side_effect=respond)
    bot = Bot("123456:offline-test-token", session=session)
    dispatcher = Dispatcher()
    dispatcher.include_router(make_router(chat.dialog))
    chat.sdk.achat.return_value = model_answer(outcome="clarify", day="завтра", topic="сдать отчёт")
    user = {"id": 42, "first_name": "Ира", "is_bot": False}
    msg = {
        "message_id": 1,
        "date": int(chat.clock().timestamp()),
        "from": user,
        "chat": {"id": 42, "type": "private"},
        "text": "Напомни завтра сдать отчёт",
    }
    await dispatcher.feed_update(bot, Update.model_validate({"update_id": 1, "message": msg}))
    reply = session.await_args.args[1]
    assert (
        isinstance(reply, SendMessage)
        and reply.chat_id == 42
        and reply.text == "Во сколько завтра напомнить?"
    )

    msg["chat"] = {"id": -12345, "type": "group", "title": "Учёба"}
    await dispatcher.feed_update(bot, Update.model_validate({"update_id": 2, "message": msg}))
    first_status, delete_status, first_answer = [call.args[1] for call in session.await_args_list]
    assert first_status.text == PROCESSING and first_answer.text == reply.text
    assert isinstance(delete_status, DeleteMessage) and delete_status.message_id == 909 and delete_status.chat_id == 42

    msg.pop("text")
    msg.update(
        chat={"id": 42, "type": "private"},
        message_id=3,
        voice={"file_id": "file-1", "file_unique_id": "voice-1", "duration": 2},
    )
    update = Update.model_validate({"update_id": 3, "message": msg})
    bot.download = chat.telegram.download
    chat.speech.transcribe.return_value = "В половине девятого утра"
    chat.sdk.achat.return_value = model_answer(
        outcome="create", continuation=True, at="08:30", time_words="в половине девятого утра"
    )
    await dispatcher.feed_update(bot, update)
    assert session.await_args_list[-3].args[1].text == PROCESSING
    assert isinstance(session.await_args_list[-2].args[1], DeleteMessage)
    confirmation = session.await_args.args[1].text
    await dispatcher.feed_update(bot, update)
    assert session.await_count == 7
    assert session.await_args.args[1].text == confirmation
    assert "04.12.2026, в 08:30 по Москве — сдать отчёт" in confirmation
    chat.telegram.download.assert_awaited_once()
    chat.speech.transcribe.assert_awaited_once_with(b"telegram voice bytes")

    worker = Delivery(chat.store, partial(send_reminder, bot), chat.clock)
    chat.clock.advance(hours=18, minutes=30)
    assert await worker.schedule_due() == await worker.consume() == 1
    reminder = session.await_args.args[1]
    assert isinstance(reminder, SendMessage) and reminder.chat_id == 42
    assert reminder.text == "Напоминание: сдать отчёт"


@pytest.mark.parametrize(
    ("request_text", "voice"),
    [
        ("Пришли все напоминания", False),
        ("Покажи, пожалуйста, мои напоминания!", False),
        ("Какие у меня есть напоминания?", True),
        ("/reminders", False),
    ],
)
async def test_list_reminders_without_gigachat_preserves_draft(chat, clock, request_text, voice):
    cards = [
        (42, 42, "забрать посылку", "scheduled", 20),
        (42, 42, "позвонить маме", "queued", 10),
        (42, 42, "сдать отчёт", "sent", -20),
        (42, 42, "проверить почту", "failed", -10),
        (51, 42, "тема другого чата", "scheduled", 5),
        (42, 51, "тема другого пользователя", "scheduled", 5),
    ]
    for number, (chat_id, user_id, topic, status, minutes) in enumerate(cards, start=10):
        ref = MessageRef(chat_id, user_id, number, clock())
        card = Reminder(
            id=str(number), chat_id=chat_id, user_id=user_id, message_id=number,
            topic=topic, status=status, due_utc=clock().astimezone(UTC) + timedelta(minutes=minutes),
        )
        await chat.store.commit(ref, Turn("Записано", reminder=card))

    ref = MessageRef(42, 42, 100, clock())
    draft = Draft(topic="купить билет")
    await chat.store.commit(ref, Turn("Когда напомнить?", draft=draft))
    chat.sdk.achat.side_effect = OSError("GigaChat offline")
    answer, request_ref = await chat.say(request_text, {}, voice=voice)
    assert answer.splitlines() == [
        "Твои напоминания (Europe/Moscow)",
        "1. 🕒 03.12.2026 14:10 — позвонить маме",
        "2. 🕒 03.12.2026 14:20 — забрать посылку",
        "3. ✅ 03.12.2026 13:40 — сдать отчёт",
        "4. ❌ 03.12.2026 13:50 — проверить почту",
        "",
        "Для изменения напиши «Измени 1», для удаления — «Удали 1».",
    ]
    assert await chat.store.draft(request_ref) == draft
    empty, _ = await chat.say("/reminders", {}, chat=75, user=75)
    assert empty == "У тебя пока нет сохранённых напоминаний."
    chat.sdk.achat.assert_not_awaited()


def test_reminder_list_splits_long_history_between_entries(clock):
    cards = [
        Reminder(
            id=str(number), chat_id=42, user_id=42, message_id=number,
            topic=f"Тема №{number} " + "📌" * 155, due_utc=clock() + timedelta(minutes=number),
        )
        for number in range(25)
    ]
    pages = reminder_list(cards, MOSCOW)
    assert len(pages) > 1
    assert all(len(page.encode("utf-16-le")) // 2 <= 4096 for page in pages)
    assert sum(page.count(". 🕒 ") for page in pages) == len(cards)
    assert "25. 🕒 " in pages[-1]


async def add_reminders(chat, count, owner=42):
    refs = []
    for index in range(1, count + 1):
        _, ref = await chat.say(
            f"Напомни через {index} минут проверить задачу {index}",
            dict(outcome="create", topic=f"проверить задачу {index}"),
            number=100 + index, chat=owner, user=owner,
        )
        refs.append(ref)
    return refs


@pytest.mark.parametrize("voice", [False, True])
async def test_edit_by_list_number_keeps_other_fields_and_updates_schedule(chat, clock, voice):
    refs = await add_reminders(chat, 2)
    await chat.say("/reminders", {}, 1)
    chat.sdk.achat.reset_mock()
    original = await chat.store.receipt(refs[1])
    answer, _ = await chat.say(
        "Измени тему второго напоминания на Сдать зачёт по истории", {}, 2, voice=voice
    )
    assert "Сдать зачёт по истории" in answer and "03.12.2026 14:02" in answer
    answer, _ = await chat.say("Измени дату напоминания номер два на завтра", {}, 3, voice=voice)
    assert "04.12.2026 14:02" in answer
    answer, _ = await chat.say("Поменяй время напоминания №2 на шесть вечера", {}, 4, voice=voice)
    assert "04.12.2026 18:00" in answer
    card = await chat.store.card(original.reminder_id)
    assert card.topic == "Сдать зачёт по истории" and card.message_id == refs[1].message_id
    assert await chat.store.redis.zscore(chat.store.schedule, card.id) == card.due_utc.timestamp()
    assert len(await chat.store.reminders_for(refs[0])) == 2
    replay, _ = await chat.say("Поменяй время напоминания №2 на шесть вечера", {}, 4, voice=voice)
    assert replay == answer
    chat.sdk.achat.assert_not_awaited()
    clock.advance(minutes=2)
    worker = Delivery(chat.store, AsyncMock(return_value=701), clock)
    assert await worker.schedule_due() == await worker.consume() == 1
    worker.send.assert_awaited_once_with(42, "Напоминание: проверить задачу 1")
    clock.now = card.due_utc
    assert await worker.schedule_due() == await worker.consume() == 1
    worker.send.assert_awaited_with(42, "Напоминание: Сдать зачёт по истории")


async def test_search_uses_inflection_and_preserves_numbers_and_draft(chat, clock):
    for number, (owner, topic) in enumerate([
        (42, "Сдать зачёт по физике"), (42, "Зачёт по истории"), (42, "Повторить историю"),
        (77, "Чужой зачёт по истории"),
    ], 1):
        await chat.say(
            f"Напомни завтра в {number + 10}:00 {topic}", dict(outcome="create", topic=topic),
            number, chat=owner, user=owner,
        )
    _, ref = await chat.say("Напомни купить хлеб", dict(outcome="clarify", topic="купить хлеб"), 5)
    await chat.say("/reminders", {}, 6)
    old_numbers = await chat.store.listed_ids(ref)
    chat.sdk.achat.reset_mock()
    answer, _ = await chat.say("Найди напоминание по зачету по истории", {}, 7, voice=True)
    assert "Найдено: 1" in answer and "2. 🕒 04.12.2026 12:00 — Зачёт по истории" in answer
    assert "Чужой" not in answer and "физике" not in answer
    assert await chat.store.listed_ids(ref) == old_numbers
    answer, _ = await chat.say("Перенеси второе напоминание на сегодня в 16:00", {}, 8)
    assert "03.12.2026 16:00" in answer
    answer, _ = await chat.say("Когда у меня зачёт по истории?", {}, 9)
    assert "2. 🕒 03.12.2026 16:00" in answer
    answer, _ = await chat.say("/search зачёт", {}, 10)
    assert "Найдено: 2" in answer
    answer, _ = await chat.say("Найди напоминания про математику", {}, 11)
    assert "напоминаний нет" in answer
    assert (await chat.store.draft(ref)).topic == "купить хлеб"
    chat.sdk.achat.assert_not_awaited()


async def test_edit_dialog_from_search_without_prior_list_and_cancel(chat, clock, open_store):
    refs = await add_reminders(chat, 2)
    answer, _ = await chat.say("/search задача 2", {}, 1)
    assert "2. 🕒" in answer
    prompt, _ = await chat.say("Измени 2", {}, 2, voice=True)
    assert "Что изменить" in prompt
    fresh = Chat(await open_store(), clock)
    result, _ = await fresh.say("Тема — Отправить письмо в МГУ", {}, 3, voice=True)
    assert "Отправить письмо в МГУ" in result
    prompt, _ = await fresh.say("Измени время первого напоминания", {}, 4)
    assert "На какое время" in prompt
    answer, _ = await fresh.say("Отмена", {}, 5)
    assert "отменено" in answer
    assert await fresh.store.pending_edit(refs[0]) is None
    await fresh.say("Измени второе напоминание", {}, 6)
    answer, _ = await fresh.say("Поменяй дату на двадцать пятое декабря", {}, 7, voice=True)
    assert "25.12.2026 14:02" in answer and "Отправить письмо в МГУ" in answer


async def test_edit_by_date_and_time_after_list_change(chat, clock):
    refs = await add_reminders(chat, 2)
    await chat.say("/reminders", {}, 3)
    await chat.say("Удали 1", {}, 4)
    answer, _ = await chat.say("Перенеси первое напоминание на завтра", {}, 5)
    assert "недоступна" in answer
    answer, _ = await chat.say("Измени во втором напоминании дату на пятницу", {}, 6)
    assert "04.12.2026 14:02" in answer
    answer, _ = await chat.say("Измени время второго напоминания на 18.05", {}, 7)
    assert "04.12.2026 18:05" in answer
    assert len(await chat.store.reminders_for(refs[0])) == 1


async def test_invalid_or_foreign_edit_does_not_change_schedule(chat, clock):
    refs = await add_reminders(chat, 1)
    other = (await add_reminders(chat, 1, owner=77))[0]
    original = (await chat.store.reminders_for(refs[0]))[0]
    await chat.say("/reminders", {}, 1)
    for index, phrase in enumerate(["Перенеси 1 на 12:00", "Перенеси 1 на завтра в 25:30",
                                    "Измени дату 1 на 31 февраля", "Измени тему 5 на тест"], 2):
        answer, _ = await chat.say(phrase, {}, index)
        assert "Напоминание изменено" not in answer
    await chat.store.remember_list(other, [original])
    result, _ = await chat.say("Переименуй 1 в тест", {}, 20, chat=77, user=77)
    assert "недоступна" in result
    assert await chat.store.card(original.id) == original
    assert await chat.store.redis.zscore(chat.store.schedule, original.id) == original.due_utc.timestamp()


async def test_edit_queued_reminder_invalidates_stale_delivery(chat, clock):
    refs = await add_reminders(chat, 1)
    await chat.say("/reminders", {}, 1)
    worker = Delivery(chat.store, AsyncMock(return_value=903), clock)
    clock.advance(minutes=1)
    assert await worker.schedule_due() == 1
    answer, _ = await chat.say("Перенеси 1 на завтра в 15:00", {}, 2)
    assert "04.12.2026 15:00" in answer
    assert await worker.consume() == 1
    worker.send.assert_not_awaited()
    clock.advance(days=1, hours=1)
    assert await worker.schedule_due() == await worker.consume() == 1
    worker.send.assert_awaited_once()
    await chat.say("Измени тему 1 на Обновлённая тема", {}, 3)
    assert (await chat.store.reminders_for(refs[0]))[0].status == "sent"
    await chat.say("/edit 1 через 10 минут", {}, 4)
    card = (await chat.store.reminders_for(refs[0]))[0]
    assert card.status == "scheduled" and card.attempts == 0 and card.telegram_message_id is None
    clock.advance(minutes=10)
    assert await worker.schedule_due() == await worker.consume() == 1
    worker.send.assert_awaited_with(42, "Напоминание: Обновлённая тема")


async def test_numbered_deletion_survives_reordering_and_restart(chat, open_store, clock):
    refs = await add_reminders(chat, 5)
    await chat.say("/reminders", {}, 6)
    clock.advance(minutes=1)
    worker = Delivery(chat.store, AsyncMock(return_value=910), clock)
    await worker.schedule_due()
    await worker.consume()
    fresh = Chat(await open_store(), clock)
    fresh.sdk.achat.side_effect = OSError("offline")
    answer, _ = await fresh.say("Удали второе напоминание", {}, 7, voice=True)
    assert "проверить задачу 2" in answer
    replay, _ = await fresh.say("Удали второе напоминание", {}, 7, voice=True)
    assert replay == answer
    duplicate, _ = await fresh.say("исходный запрос", {}, refs[1].message_id)
    assert "уже удалено" in duplicate
    rejected, _ = await fresh.say("Удали 1, 2", {}, 8)
    assert "Список изменился" in rejected
    assert len(await fresh.store.reminders_for(refs[0])) == 4
    answer, _ = await fresh.say("Удали напоминания 1, 3–4 и 4", {}, 9)
    assert answer == "Удалено напоминаний: 3."
    remaining = await fresh.store.reminders_for(refs[0])
    assert [card.topic for card in remaining] == ["проверить задачу 5"]
    assert await fresh.store.redis.zrange(fresh.store.schedule, 0, -1) == [remaining[0].id]
    fresh.sdk.achat.assert_not_awaited()


async def test_no_partial_or_cross_account_deletion(chat, clock):
    refs = await add_reminders(chat, 2)
    other = (await add_reminders(chat, 1, owner=77))[0]
    await chat.say("/reminders", {}, 1)
    for number, request in enumerate(["Удали 1 и 9", "/delete 2-1", "Удали 1 или 2", "Удали 0"], 2):
        answer, _ = await chat.say(request, {}, number)
        assert "/reminders" in answer
    mine = await chat.store.reminders_for(refs[0])
    foreign = await chat.store.reminders_for(other)
    ref = MessageRef(42, 42, 20, clock())
    result = await chat.store.delete_reminders(ref, [mine[0].id, foreign[0].id])
    assert "Список изменился" in result
    assert len(await chat.store.reminders_for(refs[0])) == 2
    assert len(await chat.store.reminders_for(other)) == 1


async def test_confirm_all_is_scoped_and_only_removes_previewed_cards(chat):
    refs = await add_reminders(chat, 2)
    other = (await add_reminders(chat, 1, owner=77))[0]
    prompt, _ = await chat.say("Удали все напоминания", {}, 1)
    assert "Выбрано: 2" in prompt
    assert 0 < await chat.store.redis.ttl(chat.store.deletion_key(refs[0])) <= 120
    answer, _ = await chat.say("Да, удалить", {}, 2, chat=77, user=77)
    assert "нет запроса" in answer
    answer, _ = await chat.say("Отмена", {}, 3)
    assert answer == "Удаление отменено."
    assert len(await chat.store.reminders_for(refs[0])) == 2
    await chat.say("Удали все мои напоминания", {}, 4)
    await chat.say("Напомни завтра в 15:00 проверить почту", dict(outcome="create", topic="проверить почту"), 5)
    answer, _ = await chat.say("Да, удалить", {}, 6)
    assert answer == "Удалено напоминаний: 2."
    assert [card.topic for card in await chat.store.reminders_for(refs[0])] == ["проверить почту"]
    assert len(await chat.store.reminders_for(other)) == 1
    prompt, _ = await chat.say("Удали напоминания на завтра", {}, 7)
    assert "Выбрано: 1" in prompt
    await chat.say("Подтверждаю удаление", {}, 8)
    assert await chat.store.reminders_for(refs[0]) == []


async def test_delete_while_delivery_is_retrying_does_not_restore_card(chat, clock):
    refs = await add_reminders(chat, 1)
    await chat.say("/reminders", {}, 1)
    started, release = asyncio.Event(), asyncio.Event()

    async def delayed_failure(chat_id, text):
        started.set()
        await release.wait()
        raise TimeoutError("Telegram timeout")

    worker = Delivery(chat.store, delayed_failure, clock)
    clock.advance(minutes=1)
    await worker.schedule_due()
    sending = asyncio.create_task(worker.consume())
    await asyncio.wait_for(started.wait(), 2)
    deleting = asyncio.create_task(chat.say("Удали 1", {}, 2))
    try:
        await asyncio.sleep(0)
        assert not deleting.done()
    finally:
        release.set()
    await asyncio.wait_for(sending, 2)
    result, _ = await asyncio.wait_for(deleting, 2)
    assert "Удалено напоминание" in result
    assert await chat.store.reminders_for(refs[0]) == []
    clock.advance(minutes=1)
    assert await worker.schedule_due() == await worker.consume() == 0


async def test_remove_queued_and_delivered_keeps_draft(chat, clock):
    refs = await add_reminders(chat, 2)
    await chat.say("Напомни завтра купить хлеб", dict(outcome="clarify", topic="купить хлеб"), 1)
    send = AsyncMock(return_value=901)
    worker = Delivery(chat.store, send, clock)
    clock.advance(minutes=1)
    await worker.schedule_due()
    await worker.consume()
    clock.advance(minutes=1)
    await worker.schedule_due()
    prompt, _ = await chat.say("Удали все доставленные напоминания", {}, 2)
    assert "Выбрано: 1" in prompt
    await chat.say("Да, удалить", {}, 3)
    await chat.say("/reminders", {}, 4)
    await chat.say("/delete 1", {}, 5)
    assert await worker.consume() == 1
    send.assert_awaited_once()
    assert await chat.store.reminders_for(refs[0]) == []
    assert (await chat.store.draft(refs[0])).topic == "купить хлеб"


async def test_official_gigachat_sdk_function_call(clock, monkeypatch):
    import httpx
    from gigachat import GigaChat

    fields = dict(outcome="clarify", topic="сдать отчёт", day="завтра")

    async def respond(client, request, **kwargs):
        body = json.loads(request.content)
        assert body["model"] == "GigaChat-2" and body["function_call"] == {"name": "extract_reminder"}
        assert body["functions"][0]["parameters"]["properties"]["after_seconds"]["type"] == "integer"
        assert json.loads(body["messages"][-1]["content"])["message_time"] == clock().isoformat()
        message = {
            "role": "assistant",
            "content": "",
            "function_call": {"name": "extract_reminder", "arguments": fields},
        }
        response = {
            "model": body["model"],
            "created": 0,
            "object": "chat.completion",
            "choices": [{"index": 0, "finish_reason": "function_call", "message": message}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        }
        return httpx.Response(200, request=request, json=response)

    monkeypatch.setattr(httpx.AsyncClient, "send", respond)
    async with GigaChat(access_token="offline", model="GigaChat-2") as sdk:
        result = await Understanding(sdk).parse("Напомни завтра сдать отчёт", clock(), MOSCOW, None)
    assert result == Extraction(**fields)

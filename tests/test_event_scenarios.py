"""Приёмочные сценарии разовых напоминаний. Старт по умолчанию 03.12.2026 14:00 МСК."""

from datetime import datetime, timedelta
from unittest.mock import AsyncMock, call

import pytest

from app.delivery import Delivery

from .chat import MOSCOW

PAST = "Указанный срок уже прошёл. На какую дату и время перенести напоминание?"
INVALID = "Не получается определить этот момент. Назови другую дату и точное время."
OTHER = "Я умею ставить разовые напоминания. Например, «напомни через час сдать отчёт»."


async def check_created(chat, ref, reply, topic, when, utc):
    """Текст и срок заданы независимо. Сверяем также реальное расписание и отправку."""
    due = datetime.fromisoformat(utc)
    cards = await chat.store.reminders_for(ref)
    assert (reply, [(c.topic, c.due_utc, c.status) for c in cards]) == (
        f"Хорошо, напомню {when} по Москве — {topic}.",
        [(topic, due, "scheduled")],
    )
    card, = cards
    assert (await chat.store.receipt(ref)).reminder_id == card.id
    assert await chat.store.draft(ref) is None
    assert await chat.store.redis.zrange(chat.store.schedule, 0, -1, withscores=True) == [
        (card.id, due.timestamp())
    ]
    send = AsyncMock(return_value=701)
    worker = Delivery(chat.store, send, chat.clock)
    chat.clock.now = due - timedelta(seconds=1)
    assert await worker.schedule_due() == 0
    chat.clock.now = due
    assert await worker.schedule_due() == await worker.consume() == 1
    send.assert_awaited_once_with(ref.chat_id, f"Напоминание: {topic}")
    assert (await chat.store.card(card.id)).status == "sent"


# Если модель вернула только тему, бот должен восстановить явные дату и время из фразы.
@pytest.mark.parametrize(
    ("phrase", "topic", "fields", "when", "utc"),
    [
        pytest.param(
            "Создай напоминание о встрече с Анной в кафе «Маяк» завтра в 09:05",
            "встреча с Анной в кафе «Маяк»", {},
            "завтра, 04.12.2026, в 09:05", "2026-12-04T06:05Z", id="E01-place",
        ),
        pytest.param(
            "Напомни в понедельник в семь вечера про репетицию",
            "репетиция", {}, "07.12.2026 в 19:00", "2026-12-07T16:00Z", id="E02-weekday",
        ),
        pytest.param(
            "Напомни послезавтра в четверть третьего дня про экскурсию",
            "экскурсия", {}, "послезавтра, 05.12.2026, в 14:15", "2026-12-05T11:15Z", id="E03-quarter",
        ),
        pytest.param(
            "Напомни через полтора часа подключиться к вебинару",
            "подключиться к вебинару", {"after_seconds": 3600, "time_words": "через полтора часа"},
            "сегодня, 03.12.2026, в 15:30", "2026-12-03T12:30Z", id="E04-wrong-model-interval",
        ),
        pytest.param(
            "Напомни через час и двадцать минут открыть регистрацию",
            "открыть регистрацию", {"after_seconds": 4800, "time_words": "через час и двадцать минут"},
            "сегодня, 03.12.2026, в 15:20", "2026-12-03T12:20Z", id="E05-compound",
        ),
        pytest.param(
            "Напомни через полминуты начать трансляцию",
            "начать трансляцию", {}, "сегодня, 03.12.2026, в 14:00:30", "2026-12-03T11:00:30Z",
            id="E06-seconds",
        ),
        pytest.param(
            "Напомни 29.02.2028 в 00:00 открыть продажу билетов",
            "открыть продажу билетов", {}, "29.02.2028 в 00:00", "2028-02-28T21:00Z", id="E07-leap",
        ),
        pytest.param(
            "Напомни 2027-01-01 в 00:15 поздравить команду",
            "поздравить команду", {}, "01.01.2027 в 00:15", "2026-12-31T21:15Z", id="E08-iso",
        ),
        pytest.param(
            "Напомни завтра в полдень о защите проекта",
            "защита проекта", {"at": "12:00", "time_words": "в полдень"},
            "завтра, 04.12.2026, в 12:00", "2026-12-04T09:00Z", id="E09-noon",
        ),
        pytest.param(
            "Напомни завтра за 15 минут до встречи в 10:00",
            "встреча", {"at": "09:45", "time_words": "за 15 минут до встречи в 10:00"},
            "завтра, 04.12.2026, в 09:45", "2026-12-04T06:45Z", id="E10-advance",
        ),
        pytest.param(
            "Напомни через два дня в 10:00 про конференцию",
            "конференция", {"day": "2026-12-05", "day_words": "через два дня", "at": "10:00", "time_words": "в 10:00"},
            "послезавтра, 05.12.2026, в 10:00", "2026-12-05T07:00Z", id="E11-days-and-clock",
        ),
        pytest.param(
            "Напомни о созвоне завтра не в 10:00, а в 11:00",
            "созвон", {"at": "11:00", "time_words": "в 11:00"},
            "завтра, 04.12.2026, в 11:00", "2026-12-04T08:00Z", id="E12-correction",
        ),
        pytest.param(
            "Напомни в 18.05 про премьеру",
            "премьера", {"at": "18:05", "time_words": "в 18.05"},
            "сегодня, 03.12.2026, в 18:05", "2026-12-03T15:05Z", id="E13-dot",
        ),
    ],
)
async def test_event_time(chat, phrase, topic, fields, when, utc):
    parsed = dict(outcome="create" if fields else "clarify", topic=topic, **fields)
    reply, ref = await chat.say(phrase, parsed)
    await check_created(chat, ref, reply, topic, when, utc)


@pytest.mark.parametrize(
    ("phrase", "fields", "expected"),
    [
        pytest.param("Напомни", {}, "О чём и когда напомнить?", id="E14-empty"),
        pytest.param("Напомни о спектакле", {"topic": "спектакль"},
                     "На какой день и во сколько напомнить?", id="E15-no-date"),
        pytest.param("Напомни о лекции 15 декабря", {"topic": "лекция"},
                     "Во сколько 15.12.2026 напомнить?", id="E16-date-only"),
        pytest.param("Напомни сегодня в 14:00 про обед", {"topic": "обед"}, PAST, id="E17-now"),
        pytest.param("Напомни 02.12.2026 в 20:00 про показ", {"topic": "показ"}, PAST, id="E18-past"),
        pytest.param("Напомни 29.02.2027 в 09:00 про забег", {"topic": "забег"}, INVALID, id="E19-non-leap"),
        pytest.param("Напомни 31 апреля 2027 в 18:00 про бал", {"topic": "бал"}, INVALID, id="E20-april"),
        pytest.param("Напомни завтра в 25:00 про матч", {"topic": "матч"},
                     "Во сколько завтра напомнить?", id="E21-bad-clock"),
        pytest.param("Напоминай каждый вторник в 16:00 про йогу", {"outcome": "other"},
                     OTHER, id="E22-recurring"),
        pytest.param("Пригласи друзей на концерт завтра в 20:00", {"outcome": "other"},
                     OTHER, id="E23-invites"),
        pytest.param("Напомни завтра в 10:00 или в 12:00 про брифинг", {"topic": "брифинг"},
                     "Во сколько завтра напомнить?", id="E24-alternatives"),
        pytest.param("Напомни 32 декабря в 18:00 про концерт", {"topic": "концерт"},
                     INVALID, id="E25-bad-day"),
    ],
)
async def test_no_event_without_valid_request(chat, phrase, fields, expected):
    reply, ref = await chat.say(phrase, {"outcome": "clarify", **fields})
    cards = await chat.store.reminders_for(ref)
    assert (reply, [(c.topic, c.due_utc) for c in cards]) == (expected, [])
    assert (await chat.store.receipt(ref)).reminder_id is None
    assert await chat.store.redis.zcard(chat.store.schedule) == 0
    draft = await chat.store.draft(ref)
    if fields.get("outcome") == "other":
        assert draft is None
    else:
        assert draft.topic == fields.get("topic") and draft.due_utc is None


async def test_E26_voice_evening_after_new_year(chat, clock):
    clock.now = datetime(2026, 12, 31, 23, 58, tzinfo=MOSCOW)
    question, ref = await chat.say(
        "Напомни завтра вечером о семейном ужине",
        dict(outcome="clarify", topic="семейный ужин", day="завтра"), voice=True,
    )
    assert question == "Во сколько завтра вечером напомнить?"
    assert await chat.store.reminders_for(ref) == []
    clock.advance(minutes=5)
    reply, ref = await chat.say("В восемь", dict(outcome="create", continuation=True), 2, voice=True)
    assert chat.speech.transcribe.await_count == 2
    await check_created(chat, ref, reply, "семейный ужин", "сегодня, 01.01.2027, в 20:00", "2027-01-01T17:00Z")


async def test_E27_expired_draft_then_new_time(chat, clock):
    question, ref = await chat.say("Напомни через минуту", dict(outcome="clarify"))
    assert question == "О чём напомнить?"
    clock.advance(minutes=2)
    reply, ref = await chat.say("Начать доклад", dict(outcome="create", continuation=True, topic="начать доклад"), 2)
    assert reply == PAST and await chat.store.reminders_for(ref) == []
    reply, ref = await chat.say("Через 10 минут", dict(outcome="create", continuation=True), 3)
    await check_created(chat, ref, reply, "начать доклад", "сегодня, 03.12.2026, в 14:12", "2026-12-03T11:12Z")


async def test_E28_replace_draft(chat):
    question, ref = await chat.say("Напомни завтра про выставку", dict(outcome="clarify", topic="выставка"))
    assert question == "Во сколько завтра напомнить?"
    assert await chat.store.reminders_for(ref) == []
    reply, ref = await chat.say(
        "Поставь напоминание в 16:00 о встрече с Олегом",
        dict(outcome="create", topic="встреча с Олегом", continuation=False), 2,
    )
    await check_created(chat, ref, reply, "встреча с Олегом", "сегодня, 03.12.2026, в 16:00", "2026-12-03T13:00Z")


async def test_E29_same_time_move_and_cancel_one(chat, clock):
    for number, topic in enumerate(("лекция", "тренировка"), 1):
        _, ref = await chat.say(f"Напомни в 15:00 — {topic}", dict(outcome="create", topic=topic), number)
    assert len(await chat.store.reminders_for(ref)) == 2
    listing, _ = await chat.say("Найди напоминание про лекцию", {}, 3)
    # При равных сроках номера определяются UUID. Берём номер из результатов поиска.
    line, = [line for line in listing.splitlines() if line.endswith("— лекция")]
    index = int(line.split(".")[0])
    moved, _ = await chat.say(f"Перенеси {index} на 16:00", {}, 4)
    assert moved == "Напоминание изменено. 03.12.2026 16:00 (Europe/Moscow) — лекция."
    deleted, _ = await chat.say(f"Удали {index}", {}, 5)
    assert deleted == "Удалено напоминание «лекция»."
    assert [card.topic for card in await chat.store.reminders_for(ref)] == ["тренировка"]
    worker = Delivery(chat.store, AsyncMock(return_value=701), clock)
    clock.advance(hours=1)
    assert await worker.schedule_due() == await worker.consume() == 1
    clock.advance(hours=1)
    assert await worker.schedule_due() == 0
    worker.send.assert_awaited_once_with(42, "Напоминание: тренировка")
    assert chat.sdk.achat.await_count == 2


async def test_E30_cancel_mass_deletion(chat, clock):
    for number, topic in enumerate(("экзамен", "концерт"), 1):
        await chat.say(f"Напомни завтра в {number + 8}:00 — {topic}", dict(outcome="create", topic=topic), number)
    prompt, ref = await chat.say("Удали напоминания на завтра", {}, 3)
    assert prompt == "Удалить напоминания на завтра? Выбрано: 2. В течение двух минут ответь «Да, удалить» или «Отмена»."
    reply, _ = await chat.say("Отмена", {}, 4)
    assert reply == "Удаление отменено."
    assert await chat.store.pending_deletion(ref) == []
    worker = Delivery(chat.store, AsyncMock(return_value=701), clock)
    clock.advance(hours=19)
    assert await worker.schedule_due() == await worker.consume() == 1
    clock.advance(hours=1)
    assert await worker.schedule_due() == await worker.consume() == 1
    assert worker.send.await_args_list == [call(42, "Напоминание: экзамен"), call(42, "Напоминание: концерт")]


async def test_lead_survives_clarification_and_crosses_midnight(chat):
    question, _ = await chat.say(
        "Напомни завтра за полчаса до вылета", dict(outcome="clarify", topic="вылет")
    )
    assert question == "Во сколько завтра начнётся событие?"
    reply, ref = await chat.say("В 00:10", dict(outcome="create", continuation=True), 2)
    await check_created(chat, ref, reply, "вылет", "сегодня, 03.12.2026, в 23:40", "2026-12-03T20:40Z")


async def test_alternatives_override_model_and_keep_relative_date(chat):
    question, ref = await chat.say(
        "Напомни через неделю в 10:00 либо в 12:00 про семинар",
        dict(outcome="create", topic="семинар", at="10:00", time_words="в 10:00"),
    )
    assert question == "Во сколько 10.12.2026 напомнить?"
    assert await chat.store.reminders_for(ref) == []
    reply, ref = await chat.say("В 12:00", dict(outcome="create", continuation=True), 2)
    await check_created(chat, ref, reply, "семинар", "10.12.2026 в 12:00", "2026-12-10T09:00Z")


async def test_dotted_date_with_dotted_time(chat):
    reply, ref = await chat.say(
        "Напомни 18.05.2027 в 09.05 про экзамен", dict(outcome="clarify", topic="экзамен")
    )
    await check_created(chat, ref, reply, "экзамен", "18.05.2027 в 09:05", "2027-05-18T06:05Z")

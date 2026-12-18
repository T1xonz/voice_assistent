"""Контрольные реплики. Время и ожидаемые сроки заданы по Москве."""

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.miniapp import record

from .chat import MOSCOW

NOW = datetime(2026, 12, 17, 16, 27, tzinfo=MOSCOW)
DATES = [
    ("через 2 дня", "2026-12-19"), ("через два дня", "2026-12-19"),
    ("спустя трое суток", "2026-12-20"), ("через одну неделю", "2026-12-24"),
    ("через две недели", "2026-12-31"), ("через месяц", "2027-01-17"),
    ("через год", "2027-12-17"), ("послезавтра", "2026-12-19"),
    ("в следующую пятницу", "2026-12-25"), ("в конце месяца", "2026-12-31"),
    ("первого числа следующего месяца", "2027-01-01"), ("25 декабря", "2026-12-25"),
    ("02.01.2027", "2027-01-02"), ("через неделю в понедельник", "2026-12-28"),
]
CLOCKS = [
    ("в 9 вечера", "21:00"), ("в девять вечера", "21:00"), ("в 21", "21:00"),
    ("в 21 час", "21:00"), ("в 21:00", "21:00"), ("в 21.00", "21:00"),
    ("в половине десятого", "09:30"), ("в полдесятого", "09:30"),
    ("без пятнадцати десять", "09:45"), ("без четверти десять", "09:45"),
    ("в полдень", "12:00"), ("в полночь", "00:00"), ("в час ночи", "01:00"),
    ("в двенадцать дня", "12:00"),
]


def moment(day, at):
    return datetime.fromisoformat(f"{day}T{at}").replace(tzinfo=MOSCOW)


async def scheduled(chat, ref, reply, topic, due, kind="reminder"):
    card, = await chat.store.reminders_for(ref)
    assert (card.topic, card.due_utc, card.event_type) == (topic, due, kind)
    assert card.status == "scheduled" and (await chat.store.receipt(ref)).reminder_id == card.id
    assert await chat.store.draft(ref) is None
    assert await chat.store.redis.zrange(chat.store.schedule, 0, -1, withscores=True) == [(card.id, due.timestamp())]
    assert topic in reply and due.strftime("%d.%m.%Y") in reply and due.strftime("%H:%M") in reply


@pytest.mark.parametrize("clock_index", range(len(CLOCKS)), ids=lambda i: f"T{i+1:02}")
@pytest.mark.parametrize("day_index", range(len(DATES)), ids=lambda i: f"D{i+1:02}")
async def test_calendar_and_clock(chat, clock, day_index, clock_index):
    clock.now = NOW
    day, expected_date = DATES[day_index]
    phrase, expected_time = CLOCKS[clock_index]
    text = f"Напомни {day} {phrase} забрать заказ"
    answer, ref = await chat.say(text, dict(outcome="clarify", topic="забрать заказ"))
    await scheduled(chat, ref, answer, "забрать заказ", moment(expected_date, expected_time))


@pytest.mark.parametrize(("text", "topic", "when"), [
    ("через 2 дня в 10 часов пойду дрочить", "пойду дрочить", "2026-12-19 10:00"),
    ("поставь через 2 дня напоминание подрочить в 9 вечера", "подрочить", "2026-12-19 21:00"),
    ("поставь через два дня напоминание подрочить в 9 вечера", "подрочить", "2026-12-19 21:00"),
    ("поставь завтра напоминание подрочить в 9 вечера", "подрочить", "2026-12-18 21:00"),
    ("напомни через два дня в 9 вечера сходить в магазин", "сходить в магазин", "2026-12-19 21:00"),
    ("через два дня сходить в магазин в 9 вечера", "сходить в магазин", "2026-12-19 21:00"),
    ("сходить в магазин напомни через два дня в 9", "сходить в магазин", "2026-12-19 09:00"),
    ("магазин через 2 дня 21:00", "магазин", "2026-12-19 21:00"),
    ("поставь мне на послезавтра на девять вечера напоминалку сходить в магазин", "сходить в магазин", "2026-12-19 21:00"),
    ("напомни   завтар  в  9 вечера   позвонить маме", "позвонить маме", "2026-12-18 21:00"),
    ("напомни через 2 часа 15 минут позвонить", "позвонить", "2026-12-17 18:42"),
    ("напомни через полтора часа позвонить", "позвонить", "2026-12-17 17:57"),
    ("напомни через час с половиной позвонить", "позвонить", "2026-12-17 17:57"),
    ("напомни через 1 день и 3 часа позвонить", "позвонить", "2026-12-18 19:27"),
    ("напомни через полторы недели позвонить", "позвонить", "2026-12-28 04:27"),
    ("напомни через 48 часов позвонить", "позвонить", "2026-12-19 16:27"),
    ("напомни через два дня позвонить", "позвонить", "2026-12-19 16:27"),
    ("напомни через два дня, точнее через три, позвонить", "позвонить", "2026-12-20 16:27"),
    ("напомни завтра в 10, хотя нет, в 11 позвонить", "позвонить", "2026-12-18 11:00"),
    ("напомни не в понедельник, а во вторник в 10 позвонить", "позвонить", "2026-12-22 10:00"),
    ("поставь на 9 утра, ой, на 9 вечера напоминание позвонить", "позвонить", "2026-12-17 21:00"),
    ("напомни купить хлеб, нет, лучше молоко в 19:00", "купить молоко", "2026-12-17 19:00"),
], ids=[f"F{i:02}" for i in range(1, 23)])
async def test_offline_voice(chat, clock, text, topic, when):
    clock.now = NOW
    chat.sdk.achat.side_effect = TimeoutError()
    answer, ref = await chat.say(text, {}, voice=True)
    await scheduled(chat, ref, answer, topic, datetime.fromisoformat(when).replace(tzinfo=MOSCOW))


@pytest.mark.parametrize("failure", ["no_call", "json", "conflict", "date", "timeout", "wrong_function", "other"])
async def test_model_failures(chat, clock, failure, caplog):
    clock.now = NOW
    text = "поставь через два дня напоминание подрочить в 9 вечера"
    fields = dict(outcome="create", topic="подрочить", at="21:00", after_seconds=172800)
    if failure == "date":
        fields["day"] = "через два дня"
    if failure == "timeout":
        chat.sdk.achat.side_effect = TimeoutError(text)
    if failure == "other":
        fields = {"outcome": "other"}
    if failure in ("no_call", "json", "wrong_function"):
        call = SimpleNamespace(name="wrong" if failure == "wrong_function" else "extract_reminder", arguments="{")
        message = SimpleNamespace(function_call=None if failure == "no_call" else call)
        chat.sdk.achat.side_effect = [SimpleNamespace(choices=[SimpleNamespace(message=message)])]
    answer, ref = await chat.say(text, fields)
    assert text not in caplog.text and "подрочить" not in caplog.text
    await scheduled(chat, ref, answer, "подрочить", moment("2026-12-19", "21:00"))


@pytest.mark.parametrize(("reply", "at"), [
    ("первый вариант", "10:00"), ("второй вариант", "11:00"), ("давай второй", "11:00"),
    ("Давай в 11", "11:00"), ("лучше в 12", "12:00"),
])
async def test_choices(chat, clock, reply, at):
    clock.now = NOW
    chat.sdk.achat.side_effect = TimeoutError()
    answer, ref = await chat.say("через 2 дня в 10 или 11 часов пойду дрочить", {})
    assert answer == "Во сколько напомнить послезавтра, 19 декабря, в 10:00 или 11:00?"
    draft = await chat.store.draft(ref)
    assert draft.day.isoformat() == "2026-12-19" and draft.topic == "пойду дрочить"
    assert await chat.store.redis.zcard(chat.store.schedule) == 0
    clock.advance(hours=9)
    answer, ref = await chat.say(reply, {}, 2)
    await scheduled(chat, ref, answer, "пойду дрочить", moment("2026-12-19", at))


@pytest.mark.parametrize("phrase", [
    "завтра через два часа", "завтра или послезавтра в 10", "утром или вечером",
    "часов в пять", "ближе к вечеру", "после обеда", "на выходных", "через несколько дней",
    "через месяц в пятницу вечером",
])
async def test_no_guess(chat, clock, phrase):
    clock.now = NOW
    answer, ref = await chat.say(f"Напомни {phrase} купить хлеб", dict(outcome="create", topic="купить хлеб", at="18:00"))
    assert "?" in answer and "уже прошёл" not in answer
    assert (await chat.store.draft(ref)).topic == "купить хлеб"
    assert await chat.store.redis.zcard(chat.store.schedule) == 0


@pytest.mark.parametrize("phrase", [
    "завтра в 10 встреча, а в 12 обед",
    "напомни через час позвонить маме и через два часа забрать заказ",
    "поставь два напоминания на 9 и 18 часов",
])
async def test_multiple(chat, clock, phrase):
    clock.now = NOW
    answer, ref = await chat.say(phrase, dict(outcome="create", topic="встреча"))
    assert "отдельно" in answer and phrase in answer
    assert await chat.store.redis.zcard(chat.store.schedule) == 0


@pytest.mark.parametrize(("phrase", "topic", "start", "end", "lead"), [
    ("встреча завтра с 14 до 16", "встреча", "2026-12-18 14:00", "2026-12-18 16:00", 0),
    ("созвон через два дня в 10 на полтора часа", "созвон", "2026-12-19 10:00", "2026-12-19 11:30", 0),
    ("напомни завтра за 30 минут до встречи в 15:00", "встреча", "2026-12-18 15:00", None, 30),
    ("конференция 25 декабря с 9 утра до 6 вечера", "конференция", "2026-12-25 09:00", "2026-12-25 18:00", 0),
])
async def test_meeting(chat, clock, phrase, topic, start, end, lead):
    clock.now = NOW
    chat.sdk.achat.side_effect = TimeoutError()
    answer, ref = await chat.say(phrase, {})
    begins = datetime.fromisoformat(start).replace(tzinfo=MOSCOW)
    await scheduled(chat, ref, answer, topic, begins - timedelta(minutes=lead), "meeting")
    card, = await chat.store.reminders_for(ref)
    info = record(card)
    assert datetime.fromisoformat(info["datetime"]) == begins
    if end:
        assert datetime.fromisoformat(info["end_time"]) == datetime.fromisoformat(end).replace(tzinfo=MOSCOW)
    else:
        assert info["end_time"] is None


@pytest.mark.parametrize("reply", ["я передумал", "отмени", "забудь"])
async def test_cancel_pending(chat, clock, reply):
    clock.now = NOW
    chat.sdk.achat.side_effect = TimeoutError()
    await chat.say("Напомни через два дня в 10 или 11 проверить почту", {})
    answer, ref = await chat.say(reply, {}, 2, voice=True)
    assert "отменил" in answer and not await chat.store.draft(ref)
    assert not await chat.store.reminders_for(ref)
    assert chat.sdk.achat.await_count == 1


async def test_move_choices_and_restore(chat, clock, open_store):
    from .chat import Chat

    clock.now = NOW
    chat.sdk.achat.side_effect = TimeoutError()
    await chat.say("Через два дня в 10 или 11 встреча с Максимом", {})
    await chat.say("нет, на следующий день", {}, 2)
    result, ref = await chat.say("перенеси ещё на час", {}, 3)
    assert "20 декабря" in result and "11:00 или 12:00" in result
    assert (await chat.store.draft(ref)).event_type == "meeting"
    restored = Chat(await open_store(), clock)
    answer, ref = await restored.say("давай второй", {}, 4)
    assert answer == "Встреча с Максимом назначена на 20 декабря в 12:00 по Москве."
    card, = await restored.store.reminders_for(ref)
    assert card.start_utc == moment("2026-12-20", "12:00")


async def test_choose_date_then_part_of_day(chat, clock):
    clock.now = NOW
    chat.sdk.achat.side_effect = TimeoutError()
    question, _ = await chat.say("Напомни завтра или послезавтра утром или вечером купить хлеб", {})
    assert "18 декабря или 19 декабря" in question
    question, _ = await chat.say("первый вариант", {}, 2)
    assert "утром или вечером" in question
    question, _ = await chat.say("второй вариант", {}, 3)
    assert "завтра вечером" in question
    answer, ref = await chat.say("в восемь", {}, 4)
    await scheduled(chat, ref, answer, "купить хлеб", moment("2026-12-18", "20:00"))


async def test_list_is_one_topic(chat, clock):
    clock.now = NOW
    topic = "купить хлеб, молоко и сыр"
    question, ref = await chat.say("завтра " + topic, dict(outcome="clarify", topic="купить хлеб"))
    assert question == "Во сколько завтра напомнить?"
    assert (await chat.store.draft(ref)).topic == topic
    answer, ref = await chat.say("в 11:30", dict(outcome="create", continuation=True), 2)
    await scheduled(chat, ref, answer, topic, moment("2026-12-18", "11:30"))


@pytest.mark.parametrize("phrase", [
    "Какая погода завтра в 19:00?", "пригласи друзей завтра в 12",
    "напоминай каждый день в 20:30 про зарядку", "привет", "Не надо завтра в 10 идти в банк",
])
async def test_offline_not_a_request(chat, clock, phrase):
    clock.now = NOW
    chat.sdk.achat.side_effect = TimeoutError()
    _, ref = await chat.say(phrase, {})
    assert not await chat.store.draft(ref) and not await chat.store.reminders_for(ref)


async def test_edit_preserves_start_and_advance(chat, clock):
    from app.miniapp import Edit, apply_edit, in_period

    clock.now = NOW
    chat.sdk.achat.side_effect = TimeoutError()
    _, ref = await chat.say("Напомни завтра за 30 минут до встречи в 00:10 на час", {})
    card, = await chat.store.reminders_for(ref)
    start = moment("2026-12-18", "00:00")
    assert card.start_utc == start + timedelta(minutes=10) and card.due_utc < start
    assert in_period(card, start, start + timedelta(days=1), MOSCOW)
    assert not in_period(card, start - timedelta(days=1), start, MOSCOW)
    await chat.say("/reminders", {}, 2)
    await chat.say("Перенеси 1 через два дня в 10", {}, 3)
    moved = await chat.store.card(card.id)
    assert moved.start_utc == moment("2026-12-19", "10:00")
    assert moved.end_time == moment("2026-12-19", "11:00")
    assert await chat.store.redis.zscore(chat.store.schedule, card.id) == moment("2026-12-19", "09:30").timestamp()
    assert apply_edit(moved, Edit(datetime=start + timedelta(hours=5)), NOW)
    assert moved.end_time == start + timedelta(hours=6)
    assert moved.due_utc == start + timedelta(hours=4, minutes=30)


async def test_legacy_card_without_lead(chat, clock):
    clock.now = NOW
    _, ref = await chat.say("Напомни завтра в 10 сдать отчёт", dict(outcome="create", topic="сдать отчёт"))
    card, = await chat.store.reminders_for(ref)
    await chat.store.redis.hdel(chat.store.cards + card.id, "lead_seconds")
    restored = await chat.store.card(card.id)
    assert restored.start_utc == card.due_utc and restored.lead_seconds == 0

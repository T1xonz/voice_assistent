import re
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from .deletion import NUMBER_WORDS
from .reminders import MessageRef
from .temporal import DAY_ORDINALS, NUMBERS, local_instant, parse_time
from .storage import Storage

EDIT = re.compile(
    r"^(?:пожалуйста[ ,]+)?(?P<verb>/edit(?:@\w+)?|измени(?:ть|те)?|поменяй(?:те)?|"
    r"(?:от)?редактир(?:уй|овать)|исправь|замени|перенеси(?:те)?|перенести|переименуй)(?=\s|$)",
    re.I,
)
FIELD = re.compile(r"^(тем[ау]|название|текст|дат[ау]|день|время|срок)\b", re.I)
INDEX_WORDS = {**NUMBERS, **NUMBER_WORDS}
DATE_ORDINALS = {}
for position, ordinal in enumerate(DAY_ORDINALS, start=1):
    INDEX_WORDS[ordinal] = position
    if ordinal.endswith("третьего"):
        neuter = ordinal.replace("третьего", "третье")
        INDEX_WORDS[ordinal.replace("третьего", "третьем")] = position
    else:
        base = ordinal.removesuffix("ого")
        neuter = base + "ое"
        INDEX_WORDS[base + "ом"] = position
    DATE_ORDINALS[neuter] = ordinal
    INDEX_WORDS[neuter] = position
DATE_WORD = re.compile(rf"\b(?:{'|'.join(DATE_ORDINALS)})\b")
INDEX = re.compile(
    r"^(?:у |в |во )?(?:напоминани[еяи] )?(?:под номером |номер |[№#]\s*)?"
    rf"(?P<number>\d{{1,9}}|{'|'.join(sorted(INDEX_WORDS, key=len, reverse=True))})\b"
    r"(?:-?(?:ое|е|го)\b)?(?:\s+напоминани[еяи]\b)?",
    re.I,
)
HELP = (
    "Укажи номер из /reminders и что изменить. Например, «Измени тему напоминания 2 на купить билеты» "
    "или «Перенеси 2 на завтра в 18:30»."
)
PROMPTS = {
    "topic": "Какой будет новая тема?",
    "date": "На какую дату перенести напоминание?",
    "time": "На какое время перенести напоминание?",
    "": "Что изменить? Например, «Тема — купить билеты», «Дата — завтра» или «Время — 18:30».",
}


def take_field(text: str) -> tuple[str, str]:
    match = FIELD.match(text)
    if not match:
        return "", text
    word = match[1].casefold()
    field = "topic"
    if word in ("дата", "дату", "день"):
        field = "date"
    elif word in ("время", "срок"):
        field = "time"
    return field, text[match.end():].lstrip(" ,:—-")


def new_deadline(value: str, field: str, current: datetime, sent_at: datetime, zone: ZoneInfo) -> datetime:
    source = value.casefold().replace("ё", "е")
    local = current.astimezone(zone)
    if field == "time":
        source = re.sub(r"^(?:на |в )?(\d{1,2})\.(\d{2})$", r"\1:\2", source)
    source = DATE_WORD.sub(lambda match: DATE_ORDINALS[match[0]], source)
    spec = parse_time(source, sent_at, zone)
    if spec.multiple or spec.question or spec.clocks or spec.dates or spec.parts or spec.invalid_clock:
        raise ValueError
    if spec.instant:
        return spec.instant
    if field == "date" and spec.day is None:
        raise ValueError
    if spec.clock is None and (not spec.day or field == "time" or spec.part or spec.topic):
        raise ValueError
    return local_instant(spec.day or local.date(), spec.clock or local.time(), zone)


async def handle_edit(
    text: str, ref: MessageRef, store: Storage, zone: ZoneInfo, now: datetime
) -> str | None:
    text = " ".join(text.split()).strip(" .!?")
    command = EDIT.match(text)
    if command:
        field, target = take_field(text[command.end():].lstrip(" ,:"))
        match = INDEX.match(target.casefold().replace("ё", "е"))
        if match:
            await store.cancel_edit(ref)
            await store.cancel_deletion(ref)
            token = match["number"]
            number = int(token) if token.isdigit() else INDEX_WORDS[token]
            listed = await store.listed_ids(ref)
            if not 1 <= number <= len(listed):
                return "Проверь номер напоминания в /reminders."
            reminder_id = listed[number - 1]
            value = target[match.end():].lstrip(" ,:—-.")
            if not field:
                field, value = take_field(value)
        else:
            pending = await store.pending_edit(ref)
            if not pending or not (field or target.startswith(("на ", "в ", "через "))):
                return HELP
            reminder_id, _ = pending
            value = target
        if command["verb"].casefold() == "переименуй" or re.match(r'^(?:на )?[«"]', value):
            field = "topic"
    else:
        pending = await store.pending_edit(ref)
        if not pending:
            return None
        if text.casefold() in {"отмена", "отмени", "отменить", "/cancel"}:
            await store.cancel_edit(ref)
            return "Редактирование отменено."
        if re.match(r"^(?:/|напомни\b|создай\b|поставь\b)", text, re.I):
            await store.cancel_edit(ref)
            return None
        reminder_id, field = pending
        if field:
            value = text
        else:
            field, value = take_field(text)

    async with store.delivery_lock(reminder_id):
        previous = await store.receipt(ref)
        if previous:
            return previous.text
        card = await store.card(reminder_id)
        if card is None or card.chat_id != ref.chat_id or card.user_id != ref.user_id:
            await store.cancel_edit(ref)
            return "Запись недоступна. Открой /reminders и проверь номер."

        if not value:
            prompt = f"«{card.topic}». {PROMPTS[field]} Ответь в течение двух минут или напиши «Отмена»."
            await store.request_edit(ref, card.id, field, prompt)
            return prompt

        reschedule = field != "topic"
        if reschedule:
            try:
                current = card.start_utc
                if current is None:
                    # A date-only task has no implicit hour to carry over.
                    spec = parse_time(value, ref.sent_at, zone)
                    if not spec.clock and not spec.instant:
                        return "Укажи дату и точное время для напоминания о задаче."
                    current = datetime.combine(card.task_date or now.astimezone(zone).date(), datetime.min.time(), zone)
                start = new_deadline(value, field, current, ref.sent_at, zone)
                due = start - timedelta(seconds=card.lead_seconds)
            except (ValueError, OverflowError):
                return "Не удалось определить срок. Повтори команду с точной датой или временем."
            if due <= now:
                return "Этот срок уже прошёл. Укажи будущую дату и время."
            if card.end_time and card.due_utc:
                card.end_time += due - card.due_utc
            card.due_utc = due
            card.task_date = None
        else:
            topic = re.sub(r"^(?:на|в)\s+", "", value, flags=re.I).strip(' «»"')
            if not 1 <= len(topic) <= 180:
                return "Укажи тему длиной от 1 до 180 символов."
            card.topic = topic

        stamp = card.stamp(zone)
        answer = f"Напоминание изменено. {stamp} ({zone.key}) — {card.topic}."
        if not reschedule and card.status in ("sent", "failed"):
            answer += " Обновлена только запись в истории."
        await store.save_edit(ref, card, reschedule, answer)
        return answer

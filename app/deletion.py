import re
from datetime import timedelta
from zoneinfo import ZoneInfo

from .reminders import MessageRef
from .storage import Storage
from .temporal import RELATIVE_DAYS

DELETE = re.compile(r"(?:/delete(?:@[a-z0-9_]+)?|удали(?:ть|те)?|убери|отмени|сотри)(?: (.*))?")
HELP = (
    "Открой /reminders и укажи номера из списка. Например, «Удали 2», "
    "«Удали 1, 3 и 5» или «Удали 2–4». Можно также написать «Удали все напоминания»."
)
NUMBER_WORDS = {
    "один": 1, "два": 2, "три": 3, "четыре": 4, "пять": 5,
    "шесть": 6, "семь": 7, "восемь": 8, "девять": 9, "десять": 10,
    "первое": 1, "второе": 2, "третье": 3, "четвертое": 4, "пятое": 5,
    "шестое": 6, "седьмое": 7, "восьмое": 8, "девятое": 9, "десятое": 10,
}
CONFIRM = {"да удалить", "подтверждаю удаление"}
CANCEL = {"нет", "отмена"}
GROUPS = {
    "доставленные": {"sent"},
    "отправленные": {"sent"},
    "недоставленные": {"failed"},
    "не доставленные": {"failed"},
    "активные": {"scheduled", "queued"},
    "ожидающие": {"scheduled", "queued"},
}


def selected_ids(selection: str, listed: list[str]) -> list[str]:
    selection = re.sub(r"\b(?:номера?|под номером)\b|[№#]", " ", selection)
    selection = re.sub(r"\b[а-я]+\b", lambda m: str(NUMBER_WORDS.get(m[0], m[0])), selection)
    selection = re.sub(r"\bс (\d+) по (\d+)\b", r"\1-\2", selection)
    selection = re.sub(r"\s*[-–—]\s*", "-", selection)
    selection = re.sub(r"\s+и\s+", " ", selection.strip())
    ids = set()
    for token in selection.split():
        if not re.fullmatch(r"[1-9]\d{0,8}(?:-[1-9]\d{0,8})?", token):
            return []
        start, _, end = token.partition("-")
        first, last = int(start), int(end or start)
        if not 1 <= first <= last <= len(listed):
            return []
        ids.update(listed[first - 1:last])
    return list(ids)


async def handle_deletion(request: str, ref: MessageRef, store: Storage, zone: ZoneInfo) -> str | None:
    if request in CONFIRM or request in CANCEL:
        ids = await store.pending_deletion(ref)
        if ids:
            if request in CANCEL:
                await store.cancel_deletion(ref)
                return "Удаление отменено."
            return await store.delete_reminders(ref, ids)
        if request in CONFIRM:
            return "Сейчас нет запроса на удаление. Открой /reminders и выбери напоминания."

    match = DELETE.fullmatch(request)
    if not match:
        return None
    await store.cancel_deletion(ref)
    target = match[1] or ""
    target = re.sub(r"\b(?:мои|напоминани[еяй])\b", " ", target)
    target = " ".join(target.split())
    if not target:
        return HELP

    group = target.removeprefix("все ").removeprefix("на ")
    if target == "все" or group in GROUPS or group in RELATIVE_DAYS:
        cards = await store.reminders_for(ref)
        if group in GROUPS:
            cards = [card for card in cards if card.status in GROUPS[group]]
        elif group in RELATIVE_DAYS:
            day = ref.sent_at.astimezone(zone).date() + timedelta(days=RELATIVE_DAYS[group])
            cards = [card for card in cards if (card.start_utc.astimezone(zone).date() if card.start_utc else card.task_date) == day]
        if not cards:
            return "Подходящих напоминаний нет."
        description = f"напоминания на {group}" if group in RELATIVE_DAYS else f"{target} напоминания"
        prompt = (
            f"Удалить {description}? Выбрано: {len(cards)}. "
            "В течение двух минут ответь «Да, удалить» или «Отмена»."
        )
        await store.request_deletion(ref, [card.id for card in cards], prompt)
        return prompt

    listed = await store.listed_ids(ref)
    ids = selected_ids(target, listed)
    if not ids:
        return HELP
    return await store.delete_reminders(ref, ids)

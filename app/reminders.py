import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel

from .understanding import EventType, Extraction


@dataclass(frozen=True)
class MessageRef:
    chat_id: int
    user_id: int
    message_id: int
    sent_at: datetime


class Draft(BaseModel):
    event_type: EventType = "reminder"
    topic: str | None = None
    day: date | None = None
    day_part: str | None = None
    lead_seconds: int = 0
    due_utc: AwareDatetime | None = None


class Reminder(BaseModel):
    id: str
    chat_id: int
    user_id: int
    message_id: int
    topic: str
    due_utc: AwareDatetime | None = None
    event_type: EventType = "reminder"
    task_status: Literal["todo", "in_progress", "done"] = "todo"
    task_date: date | None = None
    end_time: AwareDatetime | None = None
    created_at: AwareDatetime | None = None
    status: Literal["scheduled", "queued", "sent", "failed", "unscheduled"] = "scheduled"
    attempts: int = 0
    delivery_id: str | None = None
    telegram_message_id: int | None = None
    error: str | None = None

    def stamp(self, zone: ZoneInfo) -> str:
        if self.due_utc is None:
            return self.task_date.strftime("%d.%m.%Y") if self.task_date else "Без срока"
        local = self.due_utc.astimezone(zone)
        return local.strftime("%d.%m.%Y %H:%M:%S" if local.second else "%d.%m.%Y %H:%M")


class Receipt(BaseModel):
    text: str
    reminder_id: str | None = None


@dataclass
class Turn:
    text: str
    draft: Draft | None = None
    reminder: Reminder | None = None


RELATIVE_DAYS = {"сегодня": 0, "завтра": 1, "послезавтра": 2}
DAY_PART = re.compile(r"\b(?:утром|днем|вечером|ночью)\b")
PARTS = r"утра|утром|дня|днем|вечера|вечером|ночи|ночью"
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
WEEKDAYS = "понедельник вторник среду четверг пятницу субботу воскресенье".split()
NUMBER_WORDS = (
    "ноль один два три четыре пять шесть семь восемь девять десять одиннадцать двенадцать тринадцать "
    "четырнадцать пятнадцать шестнадцать семнадцать восемнадцать девятнадцать"
).split()
NUMBERS = {word: value for value, word in enumerate(NUMBER_WORDS)}
NUMBERS.update({"одну": 1, "две": 2, "двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50})
ONES = "|".join(NUMBER_WORDS[1:10])
NUMBER = rf"(?:[0-9]{{1,4}}|(?:двадцать|тридцать|сорок|пятьдесят)(?: (?:{ONES}))?|{'|'.join(NUMBERS)})"
MONTH = "|".join(MONTHS)
HOUR_ORDINALS = (
    "первого второго третьего четвертого пятого шестого седьмого восьмого девятого десятого "
    "одиннадцатого двенадцатого"
).split()
DAY_ORDINALS = (
    HOUR_ORDINALS
    + "тринадцатого четырнадцатого пятнадцатого шестнадцатого семнадцатого восемнадцатого девятнадцатого двадцатого".split()
    + [f"двадцать {word}" for word in HOUR_ORDINALS[:9]]
    + ["тридцатого", "тридцать первого"]
)
INTERVAL_HINT = re.compile(
    r"\b(?:секунд|минут|час|пол(?:час|минут|дня|года)|сут|день|дн[яе]|недел|месяц|год|лет)"
)
HOUR = (
    r"(?:[01]?\d|2[0-3]|час[ау]?|од(?:ин|ного|ному)|дв(?:а|е|ух|ум)|три|тре[хм]|"
    r"четыр(?:е|е[хм])|пят[ьи]|шест[ьи]|сем[ьи]|восемь|"
    r"восьми|девят[ьи]|десят[ьи]|[а-я]+надцат[ьи]|двадцат[ьи](?: (?:один|два|три))?)"
)
DATE_SUFFIX = (
    rf"(?:[:./-]\d| (?:{MONTH}|числа|число)\b)"
)
CALENDAR_DATE = re.compile(
    r"(?<!:)\b(?P<day>\d{1,2})"
    rf"(?:[./](?P<month>0?[1-9]|1[0-2])(?:[./](?P<year>\d{{4}}))?"
    rf"| (?P<month_name>{MONTH})(?: (?P<spoken_year>\d{{4}}))?)\b(?![./:]\d)"
)
ORDINAL_DATE = re.compile(rf"\b({'|'.join(DAY_ORDINALS)}) ({MONTH})(?: (\d{{4}}))?\b")
ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
WEEKDAY = re.compile(rf"\b(?:в|во|на) ({'|'.join(WEEKDAYS)})\b")
DATE_HINT = re.compile(rf"\b(?:{MONTH}|{'|'.join(WEEKDAYS)}|числа|число|недел[еию]|месяц[ае]?)\b")
CLOCK_DIGITS = re.compile(rf"(?<![\d./:-])([01]?\d|2[0-3]):([0-5]\d)\b(?: ({PARTS})\b)?")
CLOCK_DOT = re.compile(rf"\b(?:в|к) ([01]?\d|2[0-3])\.([0-5]\d)\b(?![./]\d)(?: ({PARTS})\b)?")
CLOCK_WORDS = re.compile(
    rf"\b(?:в|к) (?P<hour>{NUMBER}|час)(?: час(?:а|ов)?\b)?"
    rf"(?: (?P<minute>{NUMBER})(?: минут\w*\b)?)?"
    rf"(?: (?P<part>{PARTS}))?\b(?!{DATE_SUFFIX}| минут\w*\b| секунд\w*\b)"
)
INTERVAL_UNIT = r"секунд\w*|минут\w*|час(?:а|ов)?|день|дня|дней|сутки|суток|недел\w*"
DURATION = (
    r"(?:(?P<fixed>пол ?часа|полтора часа|пол ?минуты)|"
    rf"(?:(?P<amount>{NUMBER}) )?(?P<unit>{INTERVAL_UNIT}))\b"
)
INTERVAL = re.compile(rf"\b(?:через|спустя) {DURATION}")
ADVANCE = re.compile(rf"\bза {DURATION} до\b")
NEXT_INTERVAL = re.compile(rf"[ ,]*(?:(?:и|с) )?(?:(?:{NUMBER}) (?:{INTERVAL_UNIT})|полчаса|полминуты)\b")
ORDINAL = (
    r"(?:первого|второго|третьего|четвертого|пятого|шестого|седьмого|"
    r"восьмого|девятого|десятого|[а-я]+надцатого)"
)
CLOCK_FRACTION = re.compile(
    rf"\b(?P<fraction>половин[аеуы] |пол ?|четверть )(?P<ordinal>{'|'.join(HOUR_ORDINALS)})"
    rf"\b(?: (?P<part>{PARTS})\b)?"
)
CLOCK_HINT = re.compile(
    rf"\b(?:(?:[01]?\d|2[0-3]):[0-5]\d|(?:в|к|на) {HOUR}(?!{DATE_SUFFIX})|"
    rf"{HOUR} (?:часа?|часов|утра|дня|вечера|ночи)|"
    rf"(?:пол|половин[аеуы] |четверть ){ORDINAL}|без (?:четверти|пяти|десяти|\d+) {HOUR}|"
    r"полдень|полудню|полночь|полуночи)\b"
)


def local_instant(day: date, clock: time, zone: ZoneInfo) -> datetime:
    wall = datetime.combine(day, clock)
    candidates = {wall.replace(tzinfo=zone, fold=fold).astimezone(UTC) for fold in (0, 1)}
    valid = [utc for utc in candidates if utc.astimezone(zone).replace(tzinfo=None) == wall]
    if len(valid) != 1:
        raise ValueError("Это местное время пропущено или повторяется при переводе часов.")
    return valid[0]


def day_label(day: date, today: date) -> str:
    offset = (day - today).days
    return {0: "сегодня", 1: "завтра", 2: "послезавтра"}.get(offset, day.strftime("%d.%m.%Y"))


def has_clock(source: str, quote: re.Match[str]) -> bool:
    if re.fullmatch(HOUR, source.strip(" .!?")):
        return True
    return any(m.start() < quote.end() and quote.start() < m.end() for m in CLOCK_HINT.finditer(source))


def number_value(words: str) -> int:
    if words.isascii() and words.isdigit():
        return int(words)
    return sum(NUMBERS[word] for word in words.split())


def explicit_interval(source: str) -> int | None:
    match = INTERVAL.search(source)
    if not match or NEXT_INTERVAL.match(source[match.end():]):
        return None
    return duration_seconds(match)


def duration_seconds(match: re.Match[str]) -> int | None:
    if match["fixed"]:
        return {"полчаса": 1800, "полторачаса": 5400, "полминуты": 30}[match["fixed"].replace(" ", "")]
    unit = match["unit"]
    if not match["amount"] and unit not in ("секунду", "минуту", "час", "день", "сутки", "неделю"):
        return None
    amount = number_value(match["amount"]) if match["amount"] else 1
    factors = {"се": 1, "ми": 60, "ча": 3600, "не": 604800}
    return amount * factors.get(unit[:2], 86400)


def explicit_day(source: str, today: date) -> date | None:
    if match := re.search(r"\b(?:сегодня|завтра|послезавтра)\b", source):
        return today + timedelta(days=RELATIVE_DAYS[match[0]])
    if match := ISO_DATE.search(source):
        return date.fromisoformat(match[0])
    if match := CALENDAR_DATE.search(source):
        month = int(match["month"]) if match["month"] else MONTHS.index(match["month_name"]) + 1
        year = match["year"] or match["spoken_year"]
        return date(int(year) if year else today.year, month, int(match["day"]))
    if match := ORDINAL_DATE.search(source):
        return date(int(match[3]) if match[3] else today.year, MONTHS.index(match[2]) + 1, DAY_ORDINALS.index(match[1]) + 1)
    if match := WEEKDAY.search(source):
        offset = (WEEKDAYS.index(match[1]) - today.weekday()) % 7
        return today + timedelta(days=offset)
    return None


def explicit_clock(source: str, day_part: str | None) -> time | None:
    if re.search(r"\b(?:через|спустя)\b", source):
        return None
    match = CLOCK_DIGITS.search(source)
    if match is None:
        dotted = CLOCK_DOT.search(source)
        if dotted and (int(dotted[2]) > 12 or dotted[3]):
            match = dotted
    if match:
        hour, minute, part = int(match[1]), int(match[2]), match[3]
    elif fraction := CLOCK_FRACTION.search(source):
        hour = HOUR_ORDINALS.index(fraction["ordinal"])
        minute = 15 if fraction["fraction"].startswith("четверть") else 30
        part = fraction["part"]
    else:
        spoken = CLOCK_WORDS.search(source)
        if not spoken:
            return None
        hour = 1 if spoken["hour"] == "час" else number_value(spoken["hour"])
        minute = number_value(spoken["minute"]) if spoken["minute"] else 0
        part = spoken["part"]
    if hour > 23 or minute > 59:
        return None
    part = part or (day_part or "").replace("ё", "е")
    if 1 <= hour < 12 and part in ("дня", "днем", "вечера", "вечером"):
        hour += 12
    elif hour == 12 and part in ("ночи", "ночью", "утра", "утром"):
        hour = 0
    return time(hour, minute)


def normalize_time_source(source: str) -> str:
    # «в 18.05» — часы, «18.05 в 10:00» и «18.05.2027» — даты.
    if not CLOCK_DIGITS.search(source):
        source = CLOCK_DOT.sub(
            lambda m: m[0].replace(".", ":") if m[0].startswith("в ") or int(m[2]) > 12 or m[3] else m[0],
            source,
        )
    return re.sub(r"\bне (?:в )?\d{1,2}:\d{2},? а (?=(?:в )?\d{1,2}:\d{2}\b)", "", source)


def apply_time(draft: Draft, parsed: Extraction, text: str, sent_at: datetime, zone: ZoneInfo) -> None:
    local = sent_at.astimezone(zone)
    words = " ".join((parsed.time_words or "").casefold().replace("ё", "е").split())
    source = " ".join(text.casefold().replace("ё", "е").split())
    quoted = re.search(rf"(?<!\w){re.escape(words)}(?!\w)", source) if words else None
    source = normalize_time_source(source)
    if advance := ADVANCE.search(source):
        lead = duration_seconds(advance)
        if not lead:
            raise ValueError("Не удалось определить интервал до события")
        draft.lead_seconds = lead

    seconds = explicit_interval(source)
    # «Через два дня в 10:00» задаёт местную дату и час, а не ровно 48 часов.
    relative_day = None
    interval = INTERVAL.search(source)
    if seconds and interval and (interval["unit"] or "").startswith(("дн", "день", "сут", "недел")):
        rest = source[:interval.start()] + source[interval.end():]
        if CLOCK_HINT.search(rest):
            relative_day = local.date() + timedelta(seconds=seconds)
            source = rest
            seconds = None

    clocks = list(CLOCK_HINT.finditer(source))
    alternatives = any(
        re.search(r"\b(?:или|либо)\b", source[a.end():b.start()]) for a, b in zip(clocks, clocks[1:])
    )
    if alternatives:
        draft.due_utc = None
        seconds = None
    elif (
        seconds is None and relative_day is None and not advance
        and parsed.after_seconds is not None and quoted and INTERVAL_HINT.search(words)
    ):
        seconds = parsed.after_seconds
    if seconds is not None:
        draft.due_utc = sent_at.astimezone(UTC) + timedelta(seconds=seconds - draft.lead_seconds)
        draft.lead_seconds = 0
        draft.day = draft.due_utc.astimezone(zone).date()
        draft.day_part = None
        return

    part = DAY_PART.search(source)
    clock = None if alternatives else explicit_clock(source, part[0] if part else draft.day_part)
    if not alternatives and clock is None and parsed.at and (
        has_clock(source, quoted) if quoted else CLOCK_HINT.search(source)
    ):
        clock = time.fromisoformat(parsed.at)

    if part and clock is None:
        draft.day_part = "днём" if part[0] == "днем" else part[0]
        draft.due_utc = None

    day = relative_day or explicit_day(source, local.date())
    if day is None and parsed.day and parsed.day not in RELATIVE_DAYS and parsed.day_words:
        day_words = " ".join(parsed.day_words.casefold().replace("ё", "е").split())
        if DATE_HINT.search(day_words) and re.search(rf"(?<!\w){re.escape(day_words)}(?!\w)", source):
            day = date.fromisoformat(parsed.day)
    if day is not None and day != draft.day:
        if clock is None and draft.due_utc:
            clock = draft.due_utc.astimezone(zone).time()
        draft.day = day
    if clock is not None:
        day = draft.day or local.date()
        draft.due_utc = local_instant(day, clock, zone) - timedelta(seconds=draft.lead_seconds)
        draft.lead_seconds = 0
        draft.day = draft.due_utc.astimezone(zone).date()
        draft.day_part = None


def decide(
    parsed: Extraction, text: str, ref: MessageRef, pending: Draft | None, now: datetime, zone: ZoneInfo
) -> Turn:
    if parsed.outcome == "other":
        return Turn("Я умею ставить разовые напоминания. Например, «напомни через час сдать отчёт».", pending)

    draft = pending.model_copy() if pending and parsed.continuation else Draft()
    if parsed.event_type:
        draft.event_type = parsed.event_type
    if parsed.topic:
        draft.topic = parsed.topic
    try:
        apply_time(draft, parsed, text, ref.sent_at, zone)
    except (ValueError, OverflowError):
        return Turn(
            "Не получается определить этот момент. Назови другую дату и точное время.",
            Draft(topic=draft.topic, event_type=draft.event_type),
        )
    today = now.astimezone(zone).date()
    if (draft.due_utc and draft.due_utc <= now.astimezone(UTC)) or (draft.day and draft.day < today):
        return Turn(
            "Указанный срок уже прошёл. На какую дату и время перенести напоминание?",
            Draft(topic=draft.topic, event_type=draft.event_type),
        )

    if not any((draft.topic, draft.due_utc, draft.day)):
        return Turn("О чём и когда напомнить?", draft)
    if not draft.due_utc:
        day = day_label(draft.day, today) if draft.day else ""
        when = " ".join(filter(None, (day, draft.day_part)))
        if draft.lead_seconds:
            question = f"Во сколько {when} начнётся событие?" if when else "Когда начнётся событие?"
            return Turn(question, draft)
        question = f"Во сколько {when} напомнить?" if when else "На какой день и во сколько напомнить?"
        return Turn(question, draft)
    if not draft.topic:
        return Turn("О чём напомнить?", draft)

    reminder = Reminder(
        id=uuid4().hex,
        chat_id=ref.chat_id,
        user_id=ref.user_id,
        message_id=ref.message_id,
        topic=draft.topic,
        event_type=draft.event_type,
        created_at=ref.sent_at,
        due_utc=draft.due_utc,
    )
    local = draft.due_utc.astimezone(zone)
    calendar = local.strftime("%d.%m.%Y")
    label = day_label(local.date(), today)
    day_text = calendar if label == calendar else f"{label}, {calendar},"
    clock = local.strftime("%H:%M:%S" if local.second else "%H:%M")
    tz = "по Москве" if zone.key == "Europe/Moscow" else f"({zone.key}, UTC{local:%z})"
    return Turn(f"Хорошо, напомню {day_text} в {clock} {tz} — {draft.topic}.", reminder=reminder)

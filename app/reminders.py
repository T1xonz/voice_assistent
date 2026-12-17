import logging
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel

from .temporal import COMMAND, DURATION, MONTHS, TimeSpec, local_instant, parse_time, seconds_for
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
    parts: tuple[str, ...] = ()
    lead_seconds: int = 0
    clocks: tuple[time, ...] = ()
    dates: tuple[date, ...] = ()
    clock: time | None = None
    end: time | None = None
    duration: int = 0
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
    lead_seconds: int = 0

    @property
    def start_utc(self) -> datetime | None:
        return self.due_utc + timedelta(seconds=self.lead_seconds) if self.due_utc else None

    def stamp(self, zone: ZoneInfo) -> str:
        if self.due_utc is None:
            return self.task_date.strftime("%d.%m.%Y") if self.task_date else "Без срока"
        local = self.start_utc.astimezone(zone)
        return local.strftime("%d.%m.%Y %H:%M:%S" if local.second else "%d.%m.%Y %H:%M")


class Receipt(BaseModel):
    text: str
    reminder_id: str | None = None


@dataclass
class Turn:
    text: str
    draft: Draft | None = None
    reminder: Reminder | None = None


def day_label(day: date, today: date) -> str:
    offset = (day - today).days
    return {0: "сегодня", 1: "завтра", 2: "послезавтра"}.get(offset, day.strftime("%d.%m.%Y"))


log = logging.getLogger(__name__)
OTHER = "Я умею ставить разовые напоминания. Например, «напомни через час сдать отчёт»."
MEETING = re.compile(r"\b(?:встреч[ауеи]|созвон[ае]?|конференци[яию]|совещани[ея])\b", re.I)
CANCEL = {"отмена", "отмени", "отменить", "/cancel", "забудь", "я передумал", "я передумала"}
CHOICE = re.compile(r"(?:(?:давай|лучше) )?(перв\w*|втор\w*|1|2)(?: вариант)?")
SHIFT = re.compile(r"(?:перенеси |сдвинь )?(?:еще )?на (.+)")


def draft_control(request: str, pending: Draft) -> TimeSpec | Turn | None:
    if request in CANCEL:
        return Turn("Хорошо, отменил создание записи.")
    match = CHOICE.fullmatch(request)
    if match and (pending.clocks or pending.dates or pending.parts):
        index = int(match[1].startswith(("втор", "2")))
        if pending.dates:
            return TimeSpec(day=pending.dates[index])
        if pending.parts:
            return TimeSpec(part=pending.parts[index])
        return TimeSpec(clock=pending.clocks[index])
    if request.removeprefix("нет ") == "на следующий день":
        if pending.day:
            return TimeSpec(day=pending.day + timedelta(days=1))
        return Turn("Назови дату, на которую перенести запись.", pending)
    shift = SHIFT.fullmatch(request)
    if shift and DURATION.fullmatch(shift[1]):
        delta = timedelta(seconds=seconds_for(shift[1]))
        if pending.due_utc:
            return TimeSpec(instant=pending.due_utc + timedelta(seconds=pending.lead_seconds) + delta)
        if pending.clocks and pending.day:
            moved = [datetime.combine(pending.day, t) + delta for t in pending.clocks]
            if moved[0].date() == moved[-1].date():
                return TimeSpec(day=moved[0].date(), clocks=tuple(item.time() for item in moved))
        return Turn("Уточни новую дату и время.", pending)
    return None


def apply_time(draft: Draft, spec: TimeSpec, sent_at: datetime, zone: ZoneInfo) -> None:
    draft.lead_seconds = spec.lead or draft.lead_seconds
    draft.end = spec.end or draft.end
    draft.duration = spec.duration or draft.duration
    lead = timedelta(seconds=draft.lead_seconds)
    if spec.instant:
        draft.due_utc = spec.instant - lead
        start = spec.instant.astimezone(zone)
        draft.day, draft.clock = start.date(), start.time()
        draft.day_part, draft.dates, draft.clocks, draft.parts = None, (), (), ()
        return

    if draft.due_utc and not draft.clock:
        draft.clock = (draft.due_utc + lead).astimezone(zone).time()
    if spec.dates:
        draft.day, draft.dates = None, spec.dates
    elif spec.day:
        draft.day, draft.dates = spec.day, ()
    if spec.parts:
        draft.parts, draft.day_part, draft.clock = spec.parts, None, None
    if spec.clocks:
        draft.clock, draft.clocks = None, spec.clocks
    elif spec.clock:
        draft.clock, draft.clocks, draft.day_part, draft.parts = spec.clock, (), None, ()
    elif spec.part:
        draft.clock, draft.day_part, draft.parts = None, spec.part, ()
    elif spec.invalid_clock:
        draft.clock = None
    draft.due_utc = None
    if spec.question or draft.parts:
        return
    if (draft.clock or draft.clocks) and not draft.dates:
        draft.day = draft.day or sent_at.astimezone(zone).date()
        if draft.clock:
            draft.due_utc = local_instant(draft.day, draft.clock, zone) - lead


def named_date(day: date) -> str:
    return f"{day.day} {MONTHS[day.month - 1]}"


def clarify(draft: Draft, today: date, text: str) -> Turn:
    day = day_label(draft.day, today) if draft.day else ""
    if draft.dates:
        return Turn("На какой день напомнить — " + " или ".join(map(named_date, draft.dates)) + "?", draft)
    if draft.parts:
        return Turn("Когда напомнить — " + " или ".join(draft.parts) + "?", draft)
    # При двух полностью записанных метках HH:MM оставляем краткий вопрос.
    if draft.clocks and draft.day and len(re.findall(r"\b\d{1,2}:\d\d\b", text)) < 2:
        options = " или ".join(t.strftime("%H:%M") for t in draft.clocks)
        date_text = named_date(draft.day)
        if draft.event_type == "meeting" and draft.topic:
            topic = re.sub(r"^встреча\b", "встречу", draft.topic, flags=re.I)
            return Turn(f"Во сколько назначить {topic} {date_text}, в {options}?", draft)
        when = f"{day}, {date_text}" if (draft.day - today).days < 3 else date_text
        return Turn(f"Во сколько напомнить {when}, в {options}?", draft)
    if not any((draft.topic, draft.due_utc, draft.day)):
        return Turn("О чём и когда напомнить?", draft)
    if not draft.due_utc:
        when = " ".join(filter(None, (day, draft.day_part)))
        if draft.lead_seconds:
            question = f"Во сколько {when} начнётся событие?" if when else "Когда начнётся событие?"
        else:
            question = f"Во сколько {when} напомнить?" if when else "На какой день и во сколько напомнить?"
        return Turn(question, draft)
    return Turn("О чём напомнить?", draft)


def decide(
    parsed: Extraction | None, text: str, ref: MessageRef, pending: Draft | None, now: datetime,
    zone: ZoneInfo, control: TimeSpec | None = None,
) -> Turn:
    source = " ".join(text.lower().replace("ё", "е").split())
    if re.search(r"\b(?:кажд\w+|ежедневно|еженедельно|пригласи|не напоминай|не надо|не ставь|не напомни)\b", source):
        return Turn(OTHER, pending)
    command = bool(COMMAND.search(text))
    continuation = bool(pending and not command and (control or not parsed or parsed.continuation))
    draft = pending.model_copy() if continuation else Draft()
    try:
        spec = control or parse_time(text, ref.sent_at, zone, draft.day_part)
        log.info("stage=local day=%s clock=%s instant=%s ambiguous=%s multiple=%s",
                 bool(spec.day), bool(spec.clock), bool(spec.instant),
                 bool(spec.question or spec.clocks or spec.dates), spec.multiple)
        if parsed and parsed.relative_days is not None and parsed.relative_days != spec.relative_days:
            log.info("stage=local mismatch=relative_days")
        if spec.multiple:
            return Turn(f"Отправь каждое событие отдельно, чтобы я сохранил оба срока. Получил «{text[:1800]}».", pending)
        has_time = any((spec.day, spec.clock, spec.instant, spec.part, spec.parts, spec.clocks, spec.dates, spec.question))
        if pending and has_time and not command:
            if not spec.topic:
                continuation = True
                draft = pending.model_copy()
            elif not parsed or not parsed.continuation:
                continuation = False
                draft = Draft()
        if not control and (not parsed or parsed.outcome == "other"):
            if not command and (
                source.endswith("?") or re.match(r"^(?:кто|что|где|почему|сколько|какая|когда|как|привет|расскажи|покажи|какой|погода|найди|отправь)\b", source)
                or not (has_time or (pending and not pending.topic))
            ):
                return Turn(OTHER, pending)
            log.info("stage=fallback reason=%s", "other" if parsed else "missing")
        if not draft.topic or command:
            topic = parsed.topic if parsed and spec.topic else None
            corrected = re.search(r"\b(?:нет|точнее|ой)\b", source)
            enumeration = "," in spec.topic and " и " in spec.topic
            shortened = topic and spec.topic.casefold().endswith(" " + topic.casefold())
            if spec.topic and (not topic or corrected or enumeration or shortened):
                topic = spec.topic
            if topic and len(topic) <= 180:
                draft.topic = topic
        if not continuation:
            if MEETING.search(text) or spec.end or spec.duration:
                draft.event_type = "meeting"
            elif re.search(r"\bзадач[ау]\b", source):
                draft.event_type = "task"
            elif parsed and parsed.event_type:
                draft.event_type = parsed.event_type
        apply_time(draft, spec, ref.sent_at, zone)
        if spec.question:
            return Turn(spec.question, draft)
        end_time = None
        if draft.due_utc:
            start = draft.due_utc + timedelta(seconds=draft.lead_seconds)
            if draft.end:
                end_time = local_instant(draft.day, draft.end, zone)
            elif draft.duration:
                end_time = start + timedelta(seconds=draft.duration)
            if end_time and end_time <= start:
                return Turn("Окончание должно быть позже начала. Уточни время встречи.", Draft(
                    topic=draft.topic, event_type=draft.event_type, day=draft.day))
    except (ValueError, OverflowError):
        return Turn(
            "Не получается определить этот момент. Назови другую дату и точное время.",
            Draft(topic=draft.topic or (parsed.topic if parsed else None), event_type=draft.event_type),
        )
    today = now.astimezone(zone).date()
    if (draft.due_utc and draft.due_utc <= now.astimezone(UTC)) or (draft.day and draft.day < today):
        return Turn(
            "Указанный срок уже прошёл. На какую дату и время перенести напоминание?",
            Draft(topic=draft.topic, event_type=draft.event_type, lead_seconds=draft.lead_seconds,
                  duration=draft.duration, end=draft.end),
        )
    if not draft.due_utc or not draft.topic:
        return clarify(draft, today, text)

    reminder = Reminder(
        id=uuid4().hex,
        chat_id=ref.chat_id,
        user_id=ref.user_id,
        message_id=ref.message_id,
        topic=draft.topic,
        event_type=draft.event_type,
        created_at=ref.sent_at,
        due_utc=draft.due_utc,
        lead_seconds=draft.lead_seconds,
        end_time=end_time,
    )
    local = draft.due_utc.astimezone(zone)
    calendar = local.strftime("%d.%m.%Y")
    label = day_label(local.date(), today)
    day_text = calendar if label == calendar else f"{label}, {calendar},"
    clock = local.strftime("%H:%M:%S" if local.second else "%H:%M")
    tz = "по Москве" if zone.key == "Europe/Moscow" else f"({zone.key}, UTC{local:%z})"
    if pending and pending.clocks and draft.event_type == "meeting" and not draft.lead_seconds:
        topic = draft.topic[0].upper() + draft.topic[1:]
        verb = "назначена" if topic.casefold().startswith(("встреча", "конференция")) else "запланирован"
        return Turn(f"{topic} {verb} на {named_date(local.date())} в {clock} {tz}.", reminder=reminder)
    return Turn(f"Хорошо, напомню {day_text} в {clock} {tz} — {draft.topic}.", reminder=reminder)

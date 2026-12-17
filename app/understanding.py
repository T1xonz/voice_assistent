import json
import re
from datetime import date, datetime
from typing import Literal, Self
from zoneinfo import ZoneInfo

from gigachat import GigaChat
from gigachat.models import Chat
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


EventType = Literal["task", "meeting", "reminder"]


class Extraction(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    outcome: Literal["create", "clarify", "other"] = Field(description="Исход с учётом черновика")
    event_type: EventType | None = Field(default=None, description="Тип новой записи")
    continuation: bool = Field(default=False, description="Реплика дополняет сохранённую просьбу")
    topic: str | None = Field(default=None, min_length=1, max_length=180, description="Короткое действие")
    relative_days: int | None = Field(default=None, ge=0, strict=True, description="Сдвиг календарного дня для at")
    after_seconds: int | None = Field(default=None, gt=0, strict=True, description="Интервал в секундах")
    day: str | None = Field(default=None, description="сегодня, завтра, послезавтра или дата YYYY-MM-DD")
    day_words: str | None = Field(default=None, min_length=1, description="Дословное указание дня")
    at: str | None = Field(
        default=None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$", description="Время HH:MM в 24-часовом формате"
    )
    time_words: str | None = Field(default=None, min_length=1, description="Цитата времени из этой реплики")

    @field_validator("day")
    @classmethod
    def valid_day(cls, value: str | None) -> str | None:
        if value is not None and value not in ("сегодня", "завтра", "послезавтра"):
            if date.fromisoformat(value).isoformat() != value:
                raise ValueError("Нужна календарная дата YYYY-MM-DD")
        return value

    @field_validator("at", mode="before")
    @classmethod
    def normalize_at(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        match = re.fullmatch(
            r"\s*(?:в )?([01]?\d|2[0-3])[:.]([0-5]\d)(?: (утра|дня|вечера|ночи))?\s*",
            value.casefold(),
        )
        if not match:
            return value
        hour = int(match[1])
        if 1 <= hour < 12 and match[3] in ("дня", "вечера"):
            hour += 12
        elif hour == 12 and match[3] in ("ночи", "утра"):
            hour = 0
        return f"{hour:02d}:{match[2]}"

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if self.relative_days is not None and self.day is not None:
            raise ValueError("Две календарные даты")
        if self.after_seconds is not None and any(x is not None for x in (self.day, self.at, self.relative_days)):
            raise ValueError("Интервал и календарный срок несовместимы")
        if self.outcome == "other" and any((self.topic, self.after_seconds, self.day, self.at, self.relative_days is not None)):
            raise ValueError("Постороннее намерение содержит поля напоминания")
        return self


INSTRUCTION = """Разбери одну просьбу о разовом напоминании на русском языке.
Вызови extract_reminder. outcome=create, если с учётом черновика есть тема и точный срок;
clarify, если чего-то не хватает, срок неоднозначен или названо только время суток;
other для беседы, вопросов и неподдерживаемых действий, включая повторяющиеся напоминания.
continuation=true только для ответа или поправки к черновику. Самостоятельная новая просьба
начинает новый диалог. Возвращай только поля, сообщённые в ТЕКУЩЕЙ реплике.
event_type — task для задачи, meeting для встречи или созвона, reminder для прочих напоминаний.
Создание встречи или задачи означает личное напоминание, без приглашений. При уточнении времени тип опускай.
topic — исходное действие без команды и срока. Сохрани слова пользователя, включая сленг и перечисления.
Не заменяй разговорные слова эвфемизмами. Не угадывай время при нескольких вариантах.
after_seconds — только точный интервал от момента реплики («через полчаса» = 1800).
Никогда не совмещай after_seconds с at, day или relative_days.
«Через два дня» без часа — after_seconds=172800. «Через два дня в 9 вечера» —
relative_days=2, day_words «через два дня», at «21:00», time_words «в 9 вечера».
Для относительной даты с часом не вычисляй day. Верни relative_days и at.
Для встреч указывай начало в at, без вычитания интервала до уведомления.
day — «сегодня», «завтра», «послезавтра» буквально, для других дат YYYY-MM-DD.
Для календарной даты передавай в day_words слова из текущей реплики («5 декабря», «в среду»).
at — местное время строго в 24-часовом формате HH:MM без слов («в половине девятого утра» = 08:30).
Если названо точное время без даты, оно относится к дню сообщения или к дате из черновика.
В этом случае не придумывай поле day и не проси дату. Если указано «завтра» или другое
календарное число, передай его в day. Для сдвига в днях используй только relative_days.
«Напомни в восемнадцать тридцать забрать посылку» → create, at «18:30», topic «забрать посылку».
Для «вечером» час опусти и укажи time_words «вечером». Учитывай day_part из черновика:
если ранее просили напомнить вечером, ответ «в восемь» означает 20:00.
Для at или after_seconds обязательно укажи time_words — дословную цитату времени
из текущей реплики. Цитируй всё выражение вместе с предлогом, числом и единицей времени.
Пропущенные поля не передавай. Не придумывай получателей и даты.
«Напомни завтра сдать отчёт» → clarify, topic «сдать отчёт», day «завтра».
Ответ «в половине девятого утра» → create, continuation=true, at «08:30» и time_words.
«Напомни через час» → clarify, after_seconds 3600, time_words «через час».
Ответ «позвонить маме» → create, continuation=true и только topic «позвонить маме»."""


def function_schema() -> dict:
    # GigaChat functions use simple parameter types. Optional fields can be omitted.
    schema = Extraction.model_json_schema()
    properties = {}
    for name, field in schema["properties"].items():
        value = field.get("anyOf", [field])[0]
        properties[name] = {key: value[key] for key in ("type", "enum") if key in value}
        properties[name]["description"] = field["description"]
    return {
        "name": "extract_reminder",
        "description": "Извлечь поля одной просьбы о напоминании",
        "parameters": {"type": "object", "properties": properties, "required": schema["required"]},
    }


class Understanding:
    def __init__(self, client: GigaChat) -> None:
        self.client = client

    async def parse(self, text: str, sent_at: datetime, zone: ZoneInfo, pending: dict | None) -> Extraction:
        context = {
            "text": text,
            "message_time": sent_at.astimezone(zone).isoformat(),
            "timezone": zone.key,
            "pending": pending,
        }
        request = Chat.model_validate(
            {
                "messages": [
                    {"role": "system", "content": INSTRUCTION},
                    {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
                ],
                "functions": [function_schema()],
                "function_call": {"name": "extract_reminder"},
                "temperature": 0.01,
            }
        )
        answer = await self.client.achat(request)
        call = answer.choices[0].message.function_call if answer.choices else None
        if call is None or call.name != "extract_reminder":
            raise ValueError("GigaChat не вернул разбор напоминания")
        if isinstance(call.arguments, str):
            return Extraction.model_validate_json(call.arguments)
        return Extraction.model_validate(call.arguments)

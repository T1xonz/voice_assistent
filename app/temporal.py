"""Локальный разбор календаря, интервалов и времени суток."""
import calendar
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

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
NUMBERS.update({
    "одна": 1, "двое": 2, "трое": 3, "четверо": 4, "одну": 1, "две": 2,
    "двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50,
})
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
DATE_SUFFIX = (
    rf"(?:[:./-]\d| (?:{MONTH}|числа|число|днями|дней|недел\w*|суток)\b)"
)
CALENDAR_DATE = re.compile(
    r"(?<!:)\b(?P<day>\d{1,2})"
    rf"(?:[./](?P<month>0?[1-9]|1[0-2])(?:[./](?P<year>\d{{4}}))?"
    rf"| (?P<month_name>{MONTH})(?: (?P<spoken_year>\d{{4}}))?)\b(?![./:]\d)"
)
ORDINAL_DATE = re.compile(rf"\b({'|'.join(DAY_ORDINALS)}) ({MONTH})(?: (\d{{4}}))?\b")
ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
WEEKDAY = re.compile(rf"\b(?:в|во|на) (?:(следующ\w+) )?({'|'.join(WEEKDAYS)})\b")
CLOCK_DIGITS = re.compile(rf"(?<![\d./:-])([01]?\d|2[0-3]):([0-5]\d)\b(?: ({PARTS})\b)?")
CLOCK_DOT = re.compile(rf"\b(?:в|к) ([01]?\d|2[0-3])\.([0-5]\d)\b(?![./]\d)(?: ({PARTS})\b)?")
CLOCK_WORDS = re.compile(
    rf"\b(?:в|к|на) (?P<hour>{NUMBER}|час)(?: час(?:а|ов)?\b)?"
    rf"(?: (?P<minute>{NUMBER})(?: минут\w*\b)?)?"
    rf"(?: (?P<part>{PARTS}))?\b(?!{DATE_SUFFIX}| минут\w*\b| секунд\w*\b)"
)
CLOCK_FRACTION = re.compile(
    rf"\b(?P<fraction>половин[аеуы] |пол ?|четверть )(?P<ordinal>{'|'.join(HOUR_ORDINALS)})"
    rf"\b(?: (?P<part>{PARTS})\b)?"
)
MIDDAY = re.compile(r"\b(?:полдень|полудню|полночь|полуночи)\b")
MINUTES_BEFORE = {"четверти": 15, "пятнадцати": 15, "десяти": 10, "пяти": 5, "двадцати": 20}
MINUS = re.compile(
    rf"\bбез (?P<amount>{'|'.join(MINUTES_BEFORE)}) (?:минут )?(?P<hour>{NUMBER})(?: (?P<part>{PARTS}))?\b"
)


def local_instant(day: date, clock: time, zone: ZoneInfo) -> datetime:
    wall = datetime.combine(day, clock)
    candidates = {wall.replace(tzinfo=zone, fold=fold).astimezone(UTC) for fold in (0, 1)}
    valid = [utc for utc in candidates if utc.astimezone(zone).replace(tzinfo=None) == wall]
    if len(valid) != 1:
        raise ValueError("Это местное время пропущено или повторяется при переводе часов.")
    return valid[0]


def number_value(words: str) -> int:
    if words.isascii() and words.isdigit():
        return int(words)
    return sum(NUMBERS[word] for word in words.split())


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
    return None


def explicit_clock(source: str, day_part: str | None) -> time | None:
    if MIDDAY.search(source):
        return time(0 if "полноч" in source or "полуноч" in source else 12)
    if minus := MINUS.search(source):
        hour = number_value(minus["hour"])
        if hour > 23:
            raise ValueError("Недопустимый час")
        minute = MINUTES_BEFORE[minus["amount"]]
        hour = (hour - 1) % 24
        if minus["part"] in ("вечера", "дня") and hour < 12:
            hour += 12
        return time(hour, 60 - minute)
    match = CLOCK_DIGITS.search(source)
    if match is None:
        dotted = CLOCK_DOT.search(source)
        if dotted and (int(dotted[2]) > 12 or dotted[3]):
            match = dotted
    if match:
        hour, minute, part = int(match[1]), int(match[2]), match[3]
    elif fraction := CLOCK_FRACTION.search(source):
        hour = HOUR_ORDINALS.index(fraction["ordinal"]) or 12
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
    return source


UNITS = (
    (r"сек(?:унд\w*)?", 1), (r"мин(?:ут\w*)?", 60), (r"ч(?:ас(?:а|ов)?)?", 3600),
    (r"день|дня|дней|сутки|суток", 86400), (r"недел\w*", 604800),
)
LENGTH = (
    rf"(?:(?:{NUMBER}|полтор[аы]) )?(?:{'|'.join(unit for unit, _ in UNITS)})(?: с половиной)?"
    r"|пол ?(?:часа|минуты)"
)
DURATION = re.compile(rf"(?:{LENGTH})\b")
INTERVAL = re.compile(
    rf"\b(?:через|спустя) (?:(?P<length>(?:{LENGTH})(?:,? (?:и )?(?:{LENGTH}))*)"
    rf"|(?:(?P<count>{NUMBER}) )?(?P<month>месяц(?:а|ев)?|год|года|лет))\b"
)
ADVANCE = re.compile(rf"\bза ({LENGTH}) до\b")
DURING = re.compile(rf"\bна ({LENGTH})\b")
ATOM = rf"(?:\d{{1,2}}[:.]\d\d|{NUMBER}|час)(?: час(?:а|ов)?)?(?: (?:{PARTS}))?"
RANGE = re.compile(rf"\bс ({ATOM}) до ({ATOM})\b")
OPTIONS = re.compile(rf"\b(?:в |на |к )?({ATOM}) (?:или|либо) (?:в |на |к )?({ATOM})\b")
DAY_WORD = re.compile(r"\b(?:сегодня|завтра|послезавтра)\b")
EDGE = re.compile(r"\b(?:в конце месяца|первого числа следующего месяца)\b")
PART_OPTIONS = re.compile(rf"({DAY_PART.pattern}) (?:или|либо) ({DAY_PART.pattern})")
INVALID_CLOCK = re.compile(r"(?<!\d)\d{1,2}:\d{1,2}\b")
VAGUE = re.compile(
    rf"\b(?:часов в {NUMBER}|ближе к вечеру|после обеда|на выходных|через несколько \w+"
    r")\b"
)
COMMAND = re.compile(
    r"\b(?:напомни(?:те|ть)?|напоминани[ея]|напоминалку|поставь(?:те)?|создай(?:те)?|"
    r"добавь(?:те)?|запиши(?:те)?|запланируй(?:те)?)\b", re.I
)


def seconds_for(value: str) -> int:
    if value.replace(" ", "") in ("полчаса", "полминуты"):
        return 1800 if "час" in value else 30
    value, _, half = value.partition(" с ")
    words, _, unit = value.rpartition(" ")
    scale = next(scale for pattern, scale in UNITS if re.fullmatch(pattern, unit))
    count = 1.5 if words in ("полтора", "полторы") else number_value(words) if words else 1
    return int((count + (0.5 if half else 0)) * scale)


def add_months(day: date, count: int) -> date:
    year, month = divmod(day.year * 12 + day.month - 1 + count, 12)
    return date(year, month + 1, min(day.day, calendar.monthrange(year, month + 1)[1]))


def corrections(text: str) -> str:
    text = re.sub(r"\b(?:завтар|завтро|завтраа)\b", "завтра", " ".join(text.split()), flags=re.I)
    text = re.sub(r"\bне (?:в|во|на) [^,]+?,? а (?=(?:в|во|на) )", "", text, flags=re.I)
    text = re.sub(
        rf"\b(?:в|на) {ATOM},? (?:хотя нет|ой|точнее),? (?=(?:в|на) )", "", text, flags=re.I
    )
    text = re.sub(rf"\bчерез {NUMBER} \w+,? точнее (?=через {NUMBER} (?:час|дн|минут|недел))",
                  "", text, flags=re.I)
    text = re.sub(
        rf"\bчерез {NUMBER} (\w+),? точнее через ({NUMBER})\b(?! (?:час|дн|минут|недел))",
        r"через \2 \1", text, flags=re.I,
    )
    return re.sub(r"\b\w+,? нет,? лучше ", "", text, flags=re.I)


@dataclass
class TimeSpec:
    day: date | None = None
    clock: time | None = None
    instant: datetime | None = None
    part: str | None = None
    parts: tuple[str, ...] = ()
    relative_days: int | None = None
    invalid_clock: bool = False
    clocks: tuple[time, ...] = ()
    dates: tuple[date, ...] = ()
    lead: int = 0
    duration: int = 0
    end: time | None = None
    question: str = ""
    multiple: bool = False
    topic: str = ""


class Source:
    """Сохраняет регистр и орфографию темы при извлечении временных фрагментов."""

    def __init__(self, text: str):
        self.text = corrections(text)
        self.words = normalize_time_source(self.text.lower().replace("ё", "е"))

    def take(self, pattern: re.Pattern) -> re.Match | None:
        match = pattern.search(self.words)
        if match:
            start, end = match.span()
            prefix = re.search(r"\b(?:на|в|к) $", self.words[:start])
            if prefix:
                start = prefix.start()
            self.words = self.words[:start] + " " * (end - start) + self.words[end:]
        return match

    def topic(self) -> str:
        rest = "".join(c if w != " " else " " for c, w in zip(self.text, self.words, strict=False))
        rest = re.sub(r"\b(создай|поставь|добавь) (?:мне )?задачу\b", "", rest, flags=re.I)
        rest = COMMAND.sub(" ", rest)
        rest = re.sub(r"\bпожалуйста\b", "", rest, flags=re.I)
        rest = " ".join(rest.split()).strip(" .,!?:—-")
        rest = re.sub(r"^(?:(?:мне|давай|лучше|о|об|про|на|в|к)\b[ ,]*)+", "", rest, flags=re.I)
        return re.sub(r"^встреч[еиу]\b", "встреча", rest, flags=re.I)


def as_clock(fragment: str, part: str | None = None) -> time:
    result = explicit_clock("в " + fragment.replace(".", ":"), part)
    if result is None:
        raise ValueError("Некорректный час")
    return result


def read_clocks(src: Source, spec: TimeSpec, context: str | None) -> None:
    if options := src.take(PART_OPTIONS):
        spec.parts = options.groups()
    if match := src.take(RANGE):
        spec.clock, spec.end = map(as_clock, match.groups())
    elif match := src.take(OPTIONS):
        part = re.search(rf"\b({PARTS})$", match[2])
        spec.clocks = tuple(as_clock(item, part[1] if part else context) for item in match.groups())
    else:
        part = DAY_PART.search(src.words)
        for pattern in (CLOCK_DIGITS, CLOCK_FRACTION, MIDDAY, MINUS, CLOCK_WORDS):
            if match := src.take(pattern):
                spec.clock = explicit_clock(match[0], part[0] if part else context)
                break
        if not match and re.fullmatch(rf"(?:давай |лучше )?{ATOM}", src.words.strip(" .,!")):
            match = src.take(re.compile(rf"\b{ATOM}\b"))
            spec.clock = as_clock(match[0], context)
    if CLOCK_DIGITS.search(src.words):
        spec.multiple = True
    elif src.take(INVALID_CLOCK):
        spec.invalid_clock = True
        spec.clock = None
    if part := src.take(DAY_PART):
        if not spec.clock:
            spec.part = part[0].replace("днем", "днём")
    if any(pattern.search(src.words) for pattern in (CLOCK_DIGITS, CLOCK_WORDS, MIDDAY, CLOCK_FRACTION)):
        spec.multiple = True


def parse_time(text: str, sent_at: datetime, zone: ZoneInfo, context: str | None = None) -> TimeSpec:
    src = Source(text)
    local = sent_at.astimezone(zone)
    today = local.date()
    spec = TimeSpec()
    if re.search(r"\b(?:два|две|2|несколько) напоминани", src.words) or len(INTERVAL.findall(src.words)) > 1:
        return TimeSpec(multiple=True)
    if match := src.take(ADVANCE):
        spec.lead = seconds_for(match[1])
    duration = DURING.search(src.words)
    if duration:
        rest = src.words[:duration.start()] + src.words[duration.end():]
        # «На 9 часов» задаёт начало, а «в 10 на два часа» — длительность.
        if (any(p.search(rest) for p in (CLOCK_DIGITS, CLOCK_WORDS, RANGE, INTERVAL, CLOCK_FRACTION, MIDDAY))
                or re.search(r"пол|мин|сек", duration[1])):
            src.take(DURING)
            spec.duration = seconds_for(duration[1])
    if vague := src.take(VAGUE):
        spec.question = "Уточни, пожалуйста, на какой день и во сколько напомнить?"
        if vague[0].startswith(("часов", "после", "ближе")):
            spec.question = "Во сколько точно напомнить?"
    interval = src.take(INTERVAL)
    tokens = []
    for pattern in (DAY_WORD, ISO_DATE, CALENDAR_DATE, ORDINAL_DATE):
        while token := src.take(pattern):
            tokens.append((token.start(), explicit_day(token[0], today)))
    if edge := src.take(EDGE):
        first = add_months(today.replace(day=1), 1)
        tokens.append((edge.start(), first - timedelta(days=int(edge[0].startswith("в ")))))
    days = [day for _, day in sorted(tokens)]
    if re.search(r"\b\d{1,2}[./]\d{1,2}(?:[./]\d+)?\b", src.words):
        raise ValueError("Неверная дата")
    weekday = src.take(WEEKDAY)
    read_clocks(src, spec, context)
    if days:
        if len(days) > 1:
            spec.dates = tuple(days)
            src.take(re.compile(r"\b(?:или|либо)\b"))
        else:
            spec.day = days[0]
    if interval:
        has_clock = any((spec.clock, spec.clocks, spec.part, spec.parts, spec.invalid_clock, weekday, vague))
        if days:
            spec.question = "Указаны и дата, и интервал. Когда именно напомнить? Например, «завтра в 10»."
        elif interval["month"]:
            months = number_value(interval["count"] or "один")
            if not interval["month"].startswith("месяц"):
                months *= 12
            spec.day = add_months(today, months)
            if not has_clock:
                spec.clock = local.time()
        else:
            seconds = sum(seconds_for(item[0]) for item in DURATION.finditer(interval["length"]))
            if not has_clock:
                spec.instant = sent_at.astimezone(UTC) + timedelta(seconds=seconds)
            elif seconds % 86400 or not re.search(r"день|дня|дней|сут|недел", interval["length"]):
                spec.question = "Какой срок выбрать — интервал или конкретное время?"
            else:
                spec.relative_days = seconds // 86400
                spec.day = today + timedelta(days=spec.relative_days)
    if weekday:
        anchor = spec.day or today
        offset = (WEEKDAYS.index(weekday[2]) - anchor.weekday()) % 7
        if weekday[1]:
            offset = 7 - anchor.weekday() + WEEKDAYS.index(weekday[2])
        if days and offset:
            spec.question = "Дата и день недели не совпадают. На какой день напомнить?"
        else:
            spec.day = anchor + timedelta(days=offset)
    if vague and spec.day:
        spec.question = f"Во сколько {spec.day:%d.%m.%Y} напомнить?"
    spec.topic = src.topic()
    return spec

import re
from functools import lru_cache

from snowballstemmer import stemmer

from .reminders import Reminder

SEARCH = re.compile(
    r"(?:/search(?:@[a-z0-9_]+)?|найди(?:те)?|поищи|отыщи|покажи(?:те)?|"
    r"есть ли(?: у меня)? напоминани[ея]|когда(?: у меня)?(?: будет)?(?: запланирован[оа]?)?)"
    r"(?:\s+|$)(.*)"
)
SKIP = set(
    "пожалуйста все мне мои моих мое моем у меня есть из среди список списке "
    "напоминание напоминания напоминаний напоминаниях напоминании напоминалку напоминалки "
    "связанные связанное связано по о об обо про для на к ко с со в во и тему теме".split()
)
RUSSIAN = stemmer("russian")


@lru_cache(maxsize=4096)
def stem(word: str) -> str:
    return RUSSIAN.stemWord(word)


def keywords(text: str) -> set[str]:
    words = re.findall(r"[а-яa-z0-9]+", text.casefold().replace("ё", "е"))
    return {stem(word) for word in words if word not in SKIP}


def search_request(request: str) -> set[str] | None:
    match = SEARCH.fullmatch(request)
    if not match:
        return None
    return keywords(match[1])


def matching_cards(cards: list[Reminder], query: set[str]) -> list[Reminder]:
    return [card for card in cards if query <= keywords(card.topic)]

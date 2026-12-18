"""Явный запуск с реальным SDK. Telegram и рабочий Redis не используются."""

import asyncio
from datetime import datetime, time

from fakeredis import FakeAsyncRedis
from gigachat import GigaChat
from pydantic import ValidationError

from app.config import Settings
from app.reminders import MessageRef
from app.storage import Storage
from app.understanding import Understanding

from .chat import MOSCOW, Chat

NOW = datetime(2026, 12, 17, 16, 27, tzinfo=MOSCOW)
CASES = [
    ("через 2 дня в 10 или 11 часов пойду дрочить", "пойду дрочить", None),
    ("через 2 дня в 10 часов пойду дрочить", "пойду дрочить", "19.12.2026 10:00"),
    ("поставь через 2 дня напоминание подрочить в 9 вечера", "подрочить", "19.12.2026 21:00"),
    ("поставь через два дня напоминание подрочить в 9 вечера", "подрочить", "19.12.2026 21:00"),
    ("поставь завтра напоминание подрочить в 9 вечера", "подрочить", "18.12.2026 21:00"),
]


class Probe(Understanding):
    status = "not called"
    received = False

    async def parse(self, *args):
        try:
            result = await super().parse(*args)
        except (ValidationError, ValueError) as exc:
            self.status = type(exc).__name__
            self.received = True
            raise
        except Exception as exc:
            self.status = type(exc).__name__
            raise
        self.received = True
        self.status = result.outcome
        return result


async def run():
    config = Settings()
    passed = 0
    async with GigaChat(
        credentials=config.gigachat_credentials.get_secret_value(), scope=config.gigachat_scope,
        model=config.gigachat_model, ca_bundle_file=config.gigachat_ca_bundle_file,
        verify_ssl_certs=True, timeout=20,
    ) as client, FakeAsyncRedis(decode_responses=True, protocol=2) as redis:
        for index, (text, topic, stamp) in enumerate(CASES, 1):
            chat = Chat(Storage(redis, f"probe:{index}"), lambda: NOW)
            probe = Probe(client)
            chat.dialog.understanding = probe
            message = chat.message(text)
            await chat.dialog.handle(message, chat.telegram)
            ref = MessageRef(42, 42, 1, NOW)
            answer = message.answer.await_args.args[0]
            cards = await chat.store.reminders_for(ref)
            draft = await chat.store.draft(ref)
            if stamp:
                ok = (len(cards) == 1 and cards[0].stamp(MOSCOW) == stamp and cards[0].topic == topic
                      and not draft and topic in answer and stamp.split()[1] in answer)
            else:
                ok = (not cards and draft and draft.topic == topic and draft.day.isoformat() == "2026-12-19"
                      and draft.clocks == (time(10), time(11))
                      and answer == "Во сколько напомнить послезавтра, 19 декабря, в 10:00 или 11:00?")
            ok = bool(ok and probe.received)
            passed += ok
            print(f"L{index} model={probe.status} check={'PASS' if ok else 'FAIL'}", flush=True)
    if passed != len(CASES):
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(run())

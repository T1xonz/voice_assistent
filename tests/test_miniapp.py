import hmac
import json
from urllib.parse import urlencode
from uuid import uuid4

import pytest
from aiohttp.test_utils import TestClient, TestServer

from app.miniapp import make_app

from .chat import MOSCOW

TOKEN = "123456:local-test"


def headers(clock, uid=42, offset=0):
    fields = {
        "auth_date": str(int(clock().timestamp()) + offset),
        "user": json.dumps({"id": uid, "first_name": "Аня"}),
        "query_id": "example",
    }
    data = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    key = hmac.digest(b"WebAppData", TOKEN.encode(), "sha256")
    fields["hash"] = hmac.digest(key, data.encode(), "sha256").hex()
    return {"X-Telegram-Init-Data": urlencode(fields), "X-Action-Id": str(uuid4())}


@pytest.fixture
async def api(store, clock, tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("Мои записи", encoding="utf-8")
    app = make_app(store, TOKEN, MOSCOW, clock, tmp_path)
    async with TestClient(TestServer(app)) as client:
        yield client


async def test_telegram_signature_and_expiry(api, clock):
    assert (await api.get("/")).status == 200
    valid = headers(clock)
    forged = {"X-Telegram-Init-Data": valid["X-Telegram-Init-Data"].replace("42", "43")}
    for bad in [{}, forged, headers(clock, offset=-3601), headers(clock, offset=90)]:
        assert (await api.get("/api/session", headers=bad)).status == 401
    assert await (await api.get("/api/session", headers=valid)).json() == {"timezone": "Europe/Moscow"}


async def test_chat_to_web_to_chat_and_delivery(api, chat, clock, store):
    _, ref = await chat.say("Встреча с Анной завтра в 10:00", dict(outcome="create", event_type="meeting", topic="Встреча с Анной"))
    card, = await store.reminders_for(ref)
    path = f"/api/events/{card.id}"
    query = "/api/events/search?event_types=meeting&query=встречу"
    auth = headers(clock)
    assert (await (await api.get(query, headers=auth)).json())["events"][0]["id"] == card.id
    foreign = headers(clock, uid=55)
    assert (await (await api.get(query, headers=foreign)).json())["events"] == []
    assert (await api.patch(path, headers=foreign, json={"name":"чужая"})).status == 404
    assert (await api.delete(path, headers=foreign)).status == 404
    assert (await api.patch(path, headers=auth, json={"datetime":"2026-12-01T10:00Z"})).status == 400
    patch = {"name":"Совещание", "datetime":"2026-12-05T07:00Z", "end_time":"2026-12-05T08:00Z"}
    saved = await (await api.patch(path, headers=auth, json=patch)).json()
    assert saved["updated"]["end_time"] == "2026-12-05T08:00:00+00:00"
    answer, _ = await chat.say("/reminders", {}, 2)
    assert "05.12.2026 10:00 — Совещание" in answer
    await chat.say("Перенеси 1 на 11:00", {}, 3)
    assert await (await api.patch(path, headers=auth, json=patch)).json() == saved
    moved = await store.card(card.id)
    assert moved.due_utc.hour == 8 and moved.end_time.hour == 9
    assert await store.redis.zscore(store.schedule, card.id) == moved.due_utc.timestamp()
    for _ in range(2):
        deleted = await (await api.delete(path, headers=auth)).json()
        assert deleted["deleted"]["name"] == "Совещание"
    assert not await store.reminders_for(ref)
    assert await store.redis.zcard(store.schedule) == 0


async def test_task_status_period_and_optional_schedule(api, chat, clock, store):
    await chat.say("Создай задачу купить билеты завтра", dict(outcome="clarify", topic="купить билеты", event_type="task"))
    _, ref = await chat.say("В 12:00", dict(outcome="create", continuation=True), 2)
    card, = await store.reminders_for(ref)
    path = f"/api/events/{card.id}"
    period = "/api/events?event_types=task&start_time=2026-12-03T21:00Z&end_time=2026-12-04T21:00Z"
    result = await api.patch(f"/api/tasks/{card.id}/status", headers=headers(clock), json={"status":"in_progress"})
    assert (await result.json())["event"]["status"] == "in_progress"
    for patch, count in [({"date":"2026-12-05"}, 0), ({"clear_schedule":True}, 1), ({"datetime":"2026-12-04T10:00Z"}, 1)]:
        assert (await api.patch(path, headers=headers(clock), json=patch)).status == 200
        records = await (await api.get(period, headers=headers(clock))).json()
        assert len(records["events"]) == count
        assert await store.redis.zcard(store.schedule) == int("datetime" in patch)
    assert (await store.card(card.id)).task_status == "in_progress"


async def test_menu_button_and_disabled_mode(store, clock, monkeypatch, tmp_path):
    from unittest.mock import AsyncMock

    from app.config import Settings
    from app.miniapp import mini_app

    bot = AsyncMock()
    bot.token = TOKEN
    config = Settings(_env_file=None, mini_app_url=None)
    async with mini_app(config, bot, store, clock):
        bot.set_chat_menu_button.assert_not_awaited()

    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("Telegram", encoding="utf-8")
    monkeypatch.setattr("app.miniapp.DIST", tmp_path)
    config = Settings(_env_file=None, mini_app_url="https://example.org/")
    config.mini_app_port = 0
    async with mini_app(config, bot, store, clock):
        button = bot.set_chat_menu_button.await_args.kwargs["menu_button"]
        assert button.text == "Мои записи" and button.web_app.url == "https://example.org/"

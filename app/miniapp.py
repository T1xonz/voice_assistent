"""Telegram Mini App. The private chat and user IDs both come from signed initData."""

import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from datetime import date as CalendarDate
from pathlib import Path
from typing import Literal
from uuid import UUID

from aiogram.types import MenuButtonWebApp, WebAppInfo
from aiogram.utils.web_app import safe_parse_webapp_init_data
from aiohttp import web
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from .reminders import MessageRef, Receipt, Reminder
from .search import keywords, matching_cards
from .storage import Storage

DIST = Path(__file__).resolve().parents[1] / "frontend" / "dist"


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str | None = Field(default=None, min_length=1, max_length=180)
    date: CalendarDate | None = None
    datetime: AwareDatetime | None = None
    end_time: AwareDatetime | None = None
    clear_schedule: bool = False
    clear_end_time: bool = False


class Status(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["todo", "in_progress", "done"]


def apply_edit(card: Reminder, patch: Edit, now: datetime) -> bool:
    if patch.name:
        card.topic = patch.name
    if sum((bool(patch.datetime), bool(patch.date), patch.clear_schedule)) > 1:
        raise ValueError
    if patch.clear_schedule or patch.date:
        if card.event_type != "task":
            raise ValueError
        card.due_utc = card.end_time = None
        card.lead_seconds = 0
        card.task_date = patch.date
    if patch.datetime:
        due = patch.datetime.astimezone(UTC) - timedelta(seconds=card.lead_seconds)
        if due <= now:
            raise ValueError
        if card.end_time and card.due_utc:
            card.end_time += due - card.due_utc
        card.due_utc = due
        card.task_date = None
    if patch.clear_end_time:
        card.end_time = None
    if patch.end_time:
        if patch.clear_end_time or card.event_type == "reminder":
            raise ValueError
        card.end_time = patch.end_time.astimezone(UTC)
    if card.end_time and (not card.start_utc or card.end_time <= card.start_utc):
        raise ValueError
    return bool(patch.datetime or patch.date or patch.clear_schedule)


def record(card: Reminder) -> dict:
    return {
        "id": card.id, "event_type": card.event_type, "name": card.topic, "description": "",
        "status": card.task_status if card.event_type == "task" else None,
        "date": card.task_date.isoformat() if card.task_date else None,
        "datetime": card.start_utc.isoformat() if card.start_utc else None,
        "end_time": card.end_time.isoformat() if card.end_time else None,
        "created_at": card.created_at.isoformat() if card.created_at else None,
    }


def in_period(card, start, end, zone):
    if card.start_utc:
        return card.start_utc < end and (card.start_utc >= start or bool(card.end_time and card.end_time > start))
    if card.task_date:
        return start.astimezone(zone).date() <= card.task_date < end.astimezone(zone).date()
    return True  # Tasks without a deadline remain accessible.


def make_app(store: Storage, token, zone, clock, dist=None):
    dist = dist or DIST
    def authorized(handler):
        async def handle(request):
            now = clock()
            try:
                session = safe_parse_webapp_init_data(token, request.headers.get("X-Telegram-Init-Data", ""))
                if not session.user or not -timedelta(seconds=30) <= now - session.auth_date <= timedelta(hours=1):
                    raise ValueError
            except (ValueError, TypeError, OverflowError):
                raise web.HTTPUnauthorized() from None
            uid = session.user.id
            ref = MessageRef(uid, uid, 0, now)
            try:
                response = await handler(request, ref)
            except (ValueError, OverflowError):
                response = web.json_response(
                    {"error": {"message": "Проверьте название, будущий срок и время окончания."}}, status=400
                )
            response.headers["Cache-Control"] = "no-store"
            return response

        return handle

    @authorized
    async def session(request, ref):
        return web.json_response({"timezone": zone.key})

    @authorized
    async def events(request, ref):
        params = request.query
        cards = await store.reminders_for(ref)
        cards = [c for c in cards if c.event_type == params.get("event_types")]
        if request.path.endswith("/search"):
            cards = matching_cards(cards, keywords(params.get("query", "")))
            limit = 50
        else:
            start = datetime.fromisoformat(params.get("start_time", ""))
            end = datetime.fromisoformat(params.get("end_time", ""))
            if not start.tzinfo or not end.tzinfo or start >= end:
                raise ValueError
            cards = [c for c in cards if in_period(c, start, end, zone)]
            limit = 200
        return web.json_response({"events": [record(c) for c in cards[:limit]], "truncated": len(cards) > limit})

    @authorized
    async def mutate(request, ref):
        card_id = request.match_info["id"]
        delete = request.method == "DELETE"
        status = request.path.endswith("/status")
        payload = b"" if delete else await request.read()
        cache = None
        if not status:
            action = UUID(request.headers.get("X-Action-Id", ""))
            cache = f"{store.prefix}:web:{ref.user_id}:{card_id}:{request.method}:{action}"
        async with store.delivery_lock(card_id):
            if cache and (previous := await store.redis.get(cache)):
                return web.json_response(json.loads(previous))
            card = await store.card(card_id)
            if not card or (card.chat_id, card.user_id) != (ref.chat_id, ref.user_id):
                raise web.HTTPNotFound()
            reschedule = False
            if status:
                if card.event_type != "task":
                    raise ValueError
                card.task_status = Status.model_validate_json(payload).status
            elif not delete:
                reschedule = apply_edit(card, Edit.model_validate_json(payload), ref.sent_at)
            result = {"deleted" if delete else "event" if status else "updated": record(card)}
            original = MessageRef(ref.chat_id, ref.user_id, card.message_id, ref.sent_at)
            async with store.redis.pipeline(transaction=True) as tx:
                if delete:
                    tx.zrem(store.schedule, card_id)
                    tx.delete(store.cards + card_id)
                    receipt = Receipt(text="Это напоминание уже удалено.")
                else:
                    store.write_edit(tx, card, reschedule)
                    receipt = Receipt(text=f"Запись изменена. {card.stamp(zone)} — {card.topic}.", reminder_id=card_id)
                tx.set(store.receipt_key(original), receipt.model_dump_json())
                if cache:
                    tx.set(cache, json.dumps(result), ex=3600)
                await tx.execute()
            return web.json_response(result)

    async def index(request):
        return web.FileResponse(dist / "index.html", headers={"Cache-Control": "no-cache"})

    async def favicon(request):
        return web.FileResponse(dist / "favicon.svg")

    app = web.Application(client_max_size=8192)
    app.add_routes([
        web.get("/", index), web.get("/favicon.svg", favicon), web.static("/assets", dist / "assets"),
        web.get("/api/session", session), web.get("/api/events", events), web.get("/api/events/search", events),
        web.patch("/api/tasks/{id:[a-f0-9]{32}}/status", mutate),
        web.patch("/api/events/{id:[a-f0-9]{32}}", mutate),
        web.delete("/api/events/{id:[a-f0-9]{32}}", mutate),
    ])
    return app


@asynccontextmanager
async def mini_app(config, bot, store, clock):
    if not config.mini_app_url:
        yield
        return
    if not (DIST / "index.html").is_file():
        raise SystemExit("Собери Mini App командой npm --prefix frontend run build.")
    runner = web.AppRunner(make_app(store, bot.token, config.app_timezone, clock), access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, config.mini_app_host, config.mini_app_port).start()
        await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(
            text="Мои записи", web_app=WebAppInfo(url=str(config.mini_app_url))
        ))
        yield
    finally:
        await runner.cleanup()

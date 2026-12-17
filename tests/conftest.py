import os
from datetime import datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from fakeredis import FakeAsyncRedis, FakeServer
from redis.asyncio import Redis

from app.storage import Storage

from .chat import Chat


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 3, 14, tzinfo=ZoneInfo("Europe/Moscow"))

    def __call__(self):
        return self.now

    def advance(self, **delta):
        self.now += timedelta(**delta)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
async def open_store():
    url = os.getenv("VOICE_TEST_REDIS_URL")
    prefix = f"voice-lab-test:{uuid4().hex}"
    memory = FakeServer(version=(7, 4))
    clients = []

    async def connect():
        if url:
            client = Redis.from_url(url, decode_responses=True, protocol=2, socket_timeout=5)
        else:
            client = FakeAsyncRedis(server=memory, decode_responses=True, protocol=2)
        clients.append(client)
        store = Storage(client, prefix)
        await store.ensure_group()
        return store

    yield connect
    try:
        if url and clients:
            keys = [key async for key in clients[0].scan_iter(match=f"{prefix}:*")]
            if keys:
                await clients[0].delete(*keys)
    finally:
        for client in clients:
            await client.aclose()


@pytest.fixture
async def store(open_store):
    return await open_store()


@pytest.fixture
def chat(store, clock):
    return Chat(store, clock)

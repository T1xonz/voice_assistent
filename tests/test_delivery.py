import asyncio
import math
import shutil
import sys
import wave
from array import array
from contextlib import nullcontext
from datetime import UTC, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.error import URLError

import pytest

from app.config import Settings
from app.delivery import MAX_ATTEMPTS, Delivery
from app.reminders import MessageRef, Reminder, Turn
from app.speech import Speech


async def create(store, clock, *, reminder_id="report", delay=60):
    ref = MessageRef(81, 81, 100, clock())
    card = Reminder(
        id=reminder_id,
        chat_id=81,
        user_id=81,
        message_id=100,
        topic="сдать отчёт",
        due_utc=clock().astimezone(UTC) + timedelta(seconds=delay),
    )
    return await store.commit(ref, Turn(f"Записано {reminder_id}", reminder=card))


@pytest.mark.parametrize("stage", ["scheduled", "in_stream", "pending"])
async def test_restart_recovers_each_stage(stage, open_store, clock):
    old = await open_store()
    receipt = await create(old, clock)
    if stage != "scheduled":
        clock.advance(minutes=1)
        assert await old.move_due(clock()) == 1
        if stage == "pending":
            entries = await old.read_new("stopped-process", None)
            assert entries[0][1]["id"] == receipt.reminder_id
    clock.advance(minutes=5)

    fresh = await open_store()
    send = AsyncMock(return_value=501)
    worker = Delivery(fresh, send, clock)
    assert await worker.schedule_due() == int(stage == "scheduled")
    assert await worker.consume() == 1
    assert await worker.consume() == 0
    card = await fresh.card(receipt.reminder_id)
    assert (card.status, card.telegram_message_id, card.attempts) == ("sent", 501, 1)
    send.assert_awaited_once_with(81, "Напоминание: сдать отчёт")
    assert (await fresh.claim("next-process", "0-0"))[1] == []


async def test_duplicate_updates_and_stream_events_are_idempotent(store, clock):
    first, duplicate = await asyncio.gather(
        create(store, clock), create(store, clock, reminder_id="another-id")
    )
    assert first == duplicate
    clock.advance(minutes=1)
    counts = await asyncio.gather(store.move_due(clock()), store.move_due(clock()))
    assert sum(counts) == 1
    card = await store.card(first.reminder_id)
    send = AsyncMock(return_value=77)
    worker = Delivery(store, send, clock)
    event = {"id": card.id, "delivery_id": card.delivery_id}
    await store.redis.xadd(store.stream, event)
    assert await worker.consume() == 2
    await store.redis.xadd(store.stream, event)
    assert await worker.consume() == 1
    send.assert_awaited_once()
    assert (await store.card(card.id)).telegram_message_id == 77


async def test_retry_respects_delay_survives_restart_and_skips_stale_event(open_store, clock):
    store = await open_store()
    await create(store, clock)
    clock.advance(minutes=1)
    limited = RuntimeError("Too many requests")
    limited.retry_after = 17
    send = AsyncMock(side_effect=[limited, 650])
    worker = Delivery(store, send, clock)
    await worker.schedule_due()
    previous = await store.card("report")
    await worker.consume()
    card = await store.card("report")
    assert card.status == "scheduled" and card.attempts == 1 and "Too many requests" in card.error
    fresh = await open_store()
    worker = Delivery(fresh, send, clock)
    clock.advance(seconds=16)
    assert await worker.schedule_due() == await worker.consume() == 0
    clock.advance(seconds=1)
    # Replay of a previous stream entry already waiting when the next attempt is queued.
    await fresh.redis.xadd(fresh.stream, {"id": card.id, "delivery_id": previous.delivery_id})
    assert await worker.schedule_due() == 1 and await worker.consume() == 2
    card = await fresh.card(card.id)
    assert (card.status, card.attempts, card.telegram_message_id, card.error) == ("sent", 2, 650, None)
    assert send.await_count == 2


async def test_failed_after_three_send_errors(store, clock):
    await create(store, clock)
    send = AsyncMock(side_effect=RuntimeError("нет соединения"))
    worker = Delivery(store, send, clock)
    for advance in (60, 5, 10):
        clock.advance(seconds=advance)
        assert await worker.schedule_due() == 1
        assert await worker.consume() == 1
    card = await store.card("report")
    assert card.status == "failed" and card.attempts == 3 and card.telegram_message_id is None
    assert "Отправка в Telegram" in card.error and "нет соединения" in card.error
    clock.advance(days=1)
    assert await worker.schedule_due() == await worker.consume() == 0
    assert send.await_count == 3


async def test_blocked_chat_is_a_permanent_failure(store, clock):
    from aiogram.exceptions import TelegramForbiddenError
    from aiogram.methods import SendMessage

    await create(store, clock)
    clock.advance(minutes=1)
    blocked = TelegramForbiddenError(SendMessage(chat_id=81, text="Напоминание"), "bot was blocked by the user")
    send = AsyncMock(side_effect=blocked)
    worker = Delivery(store, send, clock)
    assert await worker.schedule_due() == await worker.consume() == 1
    card = await store.card("report")
    assert card.status == "failed" and card.attempts == 1 and "blocked" in card.error
    clock.advance(hours=1)
    assert await worker.schedule_due() == await worker.consume() == 0


async def test_crash_after_telegram_accepts_leaves_pending_entry(open_store, clock, monkeypatch):
    from redis.exceptions import ConnectionError

    store = await open_store()
    await create(store, clock)
    clock.advance(minutes=1)
    send = AsyncMock(side_effect=[70, 71])
    worker = Delivery(store, send, clock)
    await worker.schedule_due()
    monkeypatch.setattr(store, "finish", AsyncMock(side_effect=ConnectionError("соединение потеряно")))
    with pytest.raises(ConnectionError):
        await worker.consume()
    fresh = await open_store()
    assert (await fresh.card("report")).status == "queued"
    await Delivery(fresh, send, clock).consume()
    card = await fresh.card("report")
    assert send.await_count == 2 and card.status == "sent" and card.telegram_message_id == 71


async def test_repeated_crashes_exhaust_the_persisted_budget(open_store, clock, monkeypatch):
    from redis.exceptions import ConnectionError

    store = await open_store()
    await create(store, clock)
    clock.advance(minutes=1)
    await store.move_due(clock())
    send = AsyncMock(return_value=701)
    for attempt in range(1, MAX_ATTEMPTS + 1):
        store = await open_store()
        monkeypatch.setattr(store, "finish", AsyncMock(side_effect=ConnectionError()))
        with pytest.raises(ConnectionError):
            await Delivery(store, send, clock).consume()
        assert (await store.card("report")).attempts == attempt

    fresh = await open_store()
    worker = Delivery(fresh, send, clock)
    assert await worker.consume() == 1
    card = await fresh.card("report")
    assert card.status == "failed" and "неизвестен" in card.error
    assert card.attempts == send.await_count == MAX_ATTEMPTS
    assert await worker.consume() == 0


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="Для проверки кодека нужен FFmpeg")
async def test_real_opus_round_trip_and_temp_cleanup(tmp_path, monkeypatch):
    # Only the neural inference is simulated. Both codec conversions use real FFmpeg.
    pcm = array("f", (0.2 * math.sin(i * 2 * math.pi * 440 / 48000) for i in range(9600))).tobytes()
    tensor = Mock()
    tensor.detach.return_value.cpu.return_value.numpy.return_value.astype.return_value.tobytes.return_value = pcm
    tts = Mock()
    tts.apply_tts.return_value = tensor
    torch = Mock()
    torch.inference_mode = nullcontext
    torch.package.PackageImporter.return_value.load_pickle.return_value = tts
    def download(url, path):
        if torch.hub.download_url_to_file.call_count == 1:
            raise URLError("соединение оборвалось")
        Path(path).write_bytes(b"test weights")

    torch.hub.download_url_to_file.side_effect = download
    monkeypatch.setattr("app.speech.sleep", Mock())
    seen = []

    def recognize(path):
        seen.append(Path(path))
        with wave.open(path) as wav:
            assert (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (16000, 1, 2)
            assert wav.getnframes() == 3200
        return SimpleNamespace(text="сдать отчёт")

    asr = Mock()
    asr.transcribe.side_effect = recognize
    load_asr = Mock(return_value=asr)
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "gigaam", SimpleNamespace(load_model=load_asr))
    config = Settings(_env_file=None, silero_cache_dir=tmp_path, gigaam_cache_dir=tmp_path)
    speech = Speech(config)
    for _ in range(2):
        audio = await speech.synthesize("Напоминаю, пора сдать отчёт.")
        assert audio.startswith(b"OggS") and b"OpusHead" in audio
        assert await speech.transcribe(audio) == "сдать отчёт"
    assert all(not path.parent.exists() for path in seen)
    load_asr.assert_called_once_with(
        config.gigaam_model, device=config.speech_device, fp16_encoder=False, download_root=str(tmp_path)
    )
    torch.package.PackageImporter.assert_called_once()
    tts.apply_tts.assert_called_with(
        text="Напоминаю, пора сдать отчёт.", speaker=config.silero_speaker, sample_rate=48000
    )
    Speech(config).prepare()
    assert torch.hub.download_url_to_file.call_count == 2  # Один обрыв, одна загрузка, затем кеш.

    def broken(path):
        seen.append(Path(path))
        raise ValueError("плохая запись")

    asr.transcribe.side_effect = broken
    with pytest.raises(ValueError, match="плохая запись"):
        await speech.transcribe(audio)
    assert not seen[-1].parent.exists()

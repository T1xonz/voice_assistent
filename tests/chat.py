"""Локальный диалог с подменой Telegram, GigaAM и ответа GigaChat."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

from app.bot import PROCESSING, Dialog
from app.reminders import MessageRef
from app.understanding import Understanding

MOSCOW = ZoneInfo("Europe/Moscow")


def model_answer(**fields):
    call = SimpleNamespace(name="extract_reminder", arguments=fields)
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(function_call=call))])


class Chat:
    def __init__(self, store, clock):
        self.store, self.clock = store, clock
        self.sdk, self.speech, self.telegram = AsyncMock(), AsyncMock(), AsyncMock()
        self.dialog = Dialog(store, Understanding(self.sdk), self.speech, MOSCOW, clock)

        async def download(voice, destination):
            assert voice.file_id == "file-1"
            destination.write(b"telegram voice bytes")

        self.telegram.download.side_effect = download

    def message(self, text, number=1, *, voice=False, chat=42, user=42, sent_at=None):
        return SimpleNamespace(
            chat=SimpleNamespace(id=chat),
            from_user=SimpleNamespace(id=user),
            message_id=number,
            date=sent_at or self.clock(),
            text=None if voice else text,
            voice=SimpleNamespace(file_id="file-1") if voice else None,
            answer=AsyncMock(return_value=SimpleNamespace(delete=AsyncMock())),
        )

    async def say(self, text, fields, number=1, *, voice=False, chat=42, user=42, sent_at=None):
        self.sdk.achat.return_value = model_answer(**fields)
        msg = self.message(text, number, voice=voice, chat=chat, user=user, sent_at=sent_at)
        self.speech.transcribe.return_value = text
        await self.dialog.handle(msg, self.telegram)
        replies = [call.args[0] for call in msg.answer.await_args_list]
        assert replies[:-1] in ([], [PROCESSING])
        assert msg.answer.return_value.delete.await_count == int(replies[0] == PROCESSING)
        ref = MessageRef(chat, user, number, msg.date)
        return msg.answer.await_args.args[0], ref

    def last_model_input(self):
        request = self.sdk.achat.await_args.args[0]
        assert request.function_call.name == "extract_reminder"
        return json.loads(request.messages[-1].content)

import asyncio
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from time import sleep
from urllib.error import URLError

from .config import Settings


def ffmpeg(args: list[str], audio: bytes) -> bytes:
    result = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", *args],
        input=audio,
        capture_output=True,
        timeout=90,
        check=False,
    )
    if result.returncode:
        detail = result.stderr.decode(errors="replace").strip()[-250:]
        raise ValueError(f"Ошибка преобразования аудио: {detail}")
    return result.stdout


def wav_parts(audio: bytes, folder: Path) -> list[Path]:
    # GigaAM short-form accepts up to 25 s. Each PCM segment fits that limit.
    ffmpeg(
        [
            "-i",
            "pipe:0",
            "-map",
            "0:a:0",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            "-f",
            "segment",
            "-segment_time",
            "20",
            "-segment_format",
            "wav",
            "-reset_timestamps",
            "1",
            str(folder / "%06d.wav"),
        ],
        audio,
    )
    return sorted(folder.glob("*.wav"))


def opus_voice(float_pcm: bytes) -> bytes:
    return ffmpeg(
        [
            "-f",
            "f32le",
            "-ar",
            "48000",
            "-ac",
            "1",
            "-i",
            "pipe:0",
            "-c:a",
            "libopus",
            "-application",
            "voip",
            "-b:a",
            "32k",
            "-f",
            "ogg",
            "pipe:1",
        ],
        float_pcm,
    )


class Speech:
    def __init__(self, config: Settings) -> None:
        if shutil.which("ffmpeg") is None:
            raise RuntimeError("Установи FFmpeg и открой PowerShell заново.")
        import torch

        torch.set_num_threads(config.torch_threads)
        self.config = config
        self._asr = None
        self._tts = None
        self._asr_lock = threading.Lock()
        self._tts_lock = threading.Lock()
        self._asr_slot = asyncio.Lock()

    def _load_asr(self):
        if self._asr is None:
            import gigaam

            self._asr = gigaam.load_model(
                self.config.gigaam_model,
                device=self.config.speech_device,
                fp16_encoder=False,
                download_root=str(self.config.gigaam_cache_dir.expanduser()),
            )
        return self._asr

    def _load_tts(self):
        if self._tts is None:
            import torch

            directory = self.config.silero_cache_dir.expanduser()
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / f"{self.config.silero_model}.pt"
            if not path.is_file():
                url = f"https://models.silero.ai/models/tts/ru/{path.name}"
                for attempt in range(1, 4):
                    try:
                        torch.hub.download_url_to_file(url, str(path))
                        break
                    except (URLError, ConnectionError, TimeoutError) as exc:
                        if attempt == 3:
                            raise RuntimeError(f"Не удалось скачать {url}. Повтори подготовку моделей.") from exc
                        sleep(attempt)
            model = torch.package.PackageImporter(str(path)).load_pickle("tts_models", "model")
            model.to(torch.device(self.config.speech_device))
            self._tts = model
        return self._tts

    def prepare(self) -> str:
        audio = self._synthesize("Напоминаю, пора позвонить в деканат.")
        return self._transcribe(audio)

    def _transcribe(self, audio: bytes) -> str:
        with tempfile.TemporaryDirectory(prefix="voice-lab-") as temp:
            parts = wav_parts(audio, Path(temp))
            with self._asr_lock:
                model = self._load_asr()
                lines = [model.transcribe(str(path)).text.strip() for path in parts]
        text = " ".join(line for line in lines if line)
        if not any(character.isalnum() for character in text):
            raise ValueError("В записи не удалось разобрать слова")
        return text

    def _synthesize(self, text: str) -> bytes:
        import torch

        with self._tts_lock, torch.inference_mode():
            samples = self._load_tts().apply_tts(
                text=text, speaker=self.config.silero_speaker, sample_rate=48000
            )
            pcm = samples.detach().cpu().numpy().astype("<f4", copy=False).tobytes()
        if not pcm:
            raise ValueError("Синтезатор вернул пустое аудио")
        return opus_voice(pcm)

    async def transcribe(self, audio: bytes) -> str:
        # Queue on the event loop so ASR callers leave worker threads available for TTS.
        async with self._asr_slot:
            return await asyncio.to_thread(self._transcribe, audio)

    async def synthesize(self, text: str) -> bytes:
        return await asyncio.to_thread(self._synthesize, text)

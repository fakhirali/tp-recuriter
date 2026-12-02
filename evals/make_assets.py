"""Generate the accent and noise clips used by the eval suite.

Run once after cloning:

    uv run evals/make_assets.py

The generated WAVs are committed, so CI does not need network access or this
script; regenerate only when the test corpus changes.
"""

import asyncio
import subprocess
import wave
from pathlib import Path

import edge_tts
import numpy as np

HERE = Path(__file__).parent
ASSETS = HERE / "assets"
SAMPLE_RATE = 16_000

ACCENT_TEXT = (
    "Hi, I'm Fahad. I'm an AI engineer with two years of experience "
    "helping customers."
)
NOISE_TEXT = "I worked at a call center for two years and handled billing questions."

ACCENTS = {
    "accent_in": "en-IN-NeerjaNeural",
    "accent_ng": "en-NG-EzinneNeural",
    "accent_ph": "en-PH-RosaNeural",
    "accent_gb": "en-GB-RyanNeural",
    "accent_au": "en-AU-NatashaNeural",
}


async def synthesize(text: str, voice: str, target: Path) -> None:
    """Speak ``text`` with an Edge voice and write a 16 kHz mono WAV."""
    mp3 = target.with_suffix(".mp3")
    await edge_tts.Communicate(text, voice).save(str(mp3))
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-i",
            str(mp3),
            "-ac",
            "1",
            "-ar",
            str(SAMPLE_RATE),
            str(target),
        ],
        check=True,
    )
    mp3.unlink()


def read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as wav:
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        assert wav.getframerate() == SAMPLE_RATE
        return np.frombuffer(wav.readframes(wav.getnframes()), dtype=np.int16)


def write_wav(path: Path, samples: np.ndarray) -> None:
    clipped = np.clip(samples, -32768, 32767).astype(np.int16)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(clipped.tobytes())


def pink_noise(length: int) -> np.ndarray:
    """Pink-ish noise with the same length as the speech."""
    white = np.random.default_rng(7).normal(size=length)
    spectrum = np.fft.rfft(white)
    frequencies = np.fft.rfftfreq(length, 1 / SAMPLE_RATE)
    spectrum[1:] /= np.sqrt(frequencies[1:])
    spectrum[0] = 0
    noise = np.fft.irfft(spectrum, n=length)
    return noise / np.sqrt(np.mean(noise**2))


def mix_noise(speech_path: Path, output_path: Path, snr_db: float) -> None:
    speech = read_wav(speech_path).astype(np.float32) / 32768
    speech_rms = np.sqrt(np.mean(speech**2))
    noise = pink_noise(len(speech))
    noise *= speech_rms / (10 ** (snr_db / 20))
    mixed = speech + noise
    peak = np.max(np.abs(mixed))
    if peak > 0.98:
        mixed *= 0.98 / peak
    write_wav(output_path, mixed * 32768)


async def main() -> None:
    ASSETS.mkdir(parents=True, exist_ok=True)
    for name, voice in ACCENTS.items():
        target = ASSETS / f"{name}.wav"
        print(f"generating {target.name} ({voice})")
        await synthesize(ACCENT_TEXT, voice, target)

    source = ASSETS / "_noise_source.wav"
    print(f"generating {source.name} (en-US-AriaNeural)")
    await synthesize(NOISE_TEXT, "en-US-AriaNeural", source)
    print("mixing noise_10db.wav")
    mix_noise(source, ASSETS / "noise_10db.wav", snr_db=10)
    source.unlink()
    print("done")


if __name__ == "__main__":
    asyncio.run(main())

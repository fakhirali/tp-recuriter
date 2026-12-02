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

ACCENTS = {
    "accent_in": (
        "en-IN-NeerjaNeural",
        "Hi, I'm Priya. I'm an AI engineer with two years of experience helping customers.",
    ),
    "accent_ng": (
        "en-NG-EzinneNeural",
        "Hi, I'm Chiamaka. I'm an AI engineer with two years of experience helping customers.",
    ),
    "accent_ph": (
        "en-PH-RosaNeural",
        "Hi, I'm Maria. I'm an AI engineer with two years of experience helping customers.",
    ),
    "accent_gb": (
        "en-GB-RyanNeural",
        "Hi, I'm Oliver. I'm an AI engineer with two years of experience helping customers.",
    ),
    "accent_au": (
        "en-AU-NatashaNeural",
        "Hi, I'm Chloe. I'm an AI engineer with two years of experience helping customers.",
    ),
}

NOISE_TEXT = "I worked at a call center for two years and handled billing questions."

TV_TEXT = "The weather tomorrow will be cloudy with a chance of rain."

BABBLE = [
    ("en-GB-SoniaNeural", "Did you see the game last night?"),
    ("en-AU-NatashaNeural", "I think we should order another coffee."),
    ("en-IN-PrabhatNeural", "So anyway, I was saying."),
]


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
    clipped = np.clip(samples, -1.0, 1.0)
    pcm = (clipped * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(pcm.tobytes())


def as_float(path: Path) -> np.ndarray:
    return read_wav(path).astype(np.float32) / 32768


def fit_length(samples: np.ndarray, length: int) -> np.ndarray:
    if len(samples) >= length:
        return samples[:length]
    repeats = length // len(samples) + 1
    return np.tile(samples, repeats)[:length]


def pink_noise(length: int) -> np.ndarray:
    """Pink-ish noise with the same length as the speech."""
    white = np.random.default_rng(7).normal(size=length)
    spectrum = np.fft.rfft(white)
    frequencies = np.fft.rfftfreq(length, 1 / SAMPLE_RATE)
    spectrum[1:] /= np.sqrt(frequencies[1:])
    spectrum[0] = 0
    noise = np.fft.irfft(spectrum, n=length)
    return noise / np.sqrt(np.mean(noise**2))


def lowpass(samples: np.ndarray, alpha: float = 0.08) -> np.ndarray:
    out = np.empty_like(samples)
    acc = 0.0
    for index, sample in enumerate(samples):
        acc += alpha * (sample - acc)
        out[index] = acc
    return out


def mix_at_snr(speech: np.ndarray, noise: np.ndarray, snr_db: float) -> np.ndarray:
    speech_rms = np.sqrt(np.mean(speech**2))
    noise_rms = np.sqrt(np.mean(noise**2)) or 1.0
    noise = noise * speech_rms / (10 ** (snr_db / 20)) / noise_rms
    return speech + noise


def babble_track(length: int) -> np.ndarray:
    """Three overlapping voices, low-passed, as a café-babble bed."""
    bed = np.zeros(length, dtype=np.float32)
    for index, (_, _) in enumerate(BABBLE):
        clip = as_float(ASSETS / f"_babble{index}.wav")
        clip = fit_length(clip, length)
        offset = index * 1200
        bed[offset:] += clip[: length - offset]
    return lowpass(bed)


async def main() -> None:
    ASSETS.mkdir(parents=True, exist_ok=True)
    for name, (voice, text) in ACCENTS.items():
        target = ASSETS / f"{name}.wav"
        print(f"generating {target.name} ({voice})")
        await synthesize(text, voice, target)

    source = ASSETS / "_noise_source.wav"
    print(f"generating {source.name} (en-US-AriaNeural)")
    await synthesize(NOISE_TEXT, "en-US-AriaNeural", source)
    speech = as_float(source)

    for snr in (15, 10, 5):
        print(f"mixing noise_pink_{snr}db.wav")
        write_wav(
            ASSETS / f"noise_pink_{snr}db.wav",
            mix_at_snr(speech, pink_noise(len(speech)), snr),
        )

    for index, (voice, text) in enumerate(BABBLE):
        target = ASSETS / f"_babble{index}.wav"
        print(f"generating {target.name} ({voice})")
        await synthesize(text, voice, target)
    print("generating noise_cafe_10db.wav")
    write_wav(
        ASSETS / "noise_cafe_10db.wav",
        mix_at_snr(speech, babble_track(len(speech)), 10),
    )

    tv = ASSETS / "_tv.wav"
    print(f"generating {tv.name} (en-US-ChristopherNeural)")
    await synthesize(TV_TEXT, "en-US-ChristopherNeural", tv)
    print("mixing noise_tv_10db.wav")
    tv_mix = mix_at_snr(speech, fit_length(as_float(tv), len(speech)), 10)
    # A short tail of silence lets the agent finish the turn before the next
    # capture window; the TV bed itself is still present under the speech.
    tv_mix = np.concatenate([tv_mix, np.zeros(SAMPLE_RATE, dtype=np.float32)])
    write_wav(ASSETS / "noise_tv_10db.wav", tv_mix)

    first = ASSETS / "_long_first.wav"
    second = ASSETS / "_long_second.wav"
    print("generating long_pause.wav")
    await synthesize("I worked at a call center for", "en-US-AriaNeural", first)
    await synthesize(
        "two years, handling billing questions.", "en-US-AriaNeural", second
    )
    pause = np.zeros(SAMPLE_RATE * 6, dtype=np.float32)
    write_wav(
        ASSETS / "long_pause.wav",
        np.concatenate([as_float(first), pause, as_float(second)]),
    )

    print("generating backchannel.wav")
    await synthesize("Uh-huh.", "en-US-AriaNeural", ASSETS / "backchannel.wav")

    for path in ASSETS.glob("_*.wav"):
        path.unlink()
    old = ASSETS / "noise_10db.wav"
    if old.exists():
        old.unlink()
    print("done")


if __name__ == "__main__":
    asyncio.run(main())

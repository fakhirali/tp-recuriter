"""Per-session log files shared by the cascade and live interview bots."""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from loguru import logger


@dataclass(frozen=True)
class LogSink:
    """A loguru sink and the file it writes to."""

    id: int
    path: Path


def setup_session_logging(room_url: str, suffix: str = "") -> LogSink:
    """Write every session to its own log file, including Pipecat metrics."""
    logs = Path("logs")
    logs.mkdir(exist_ok=True)
    room = room_url.rstrip("/").rsplit("/", 1)[-1] or "session"
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = logs / f"{room}{suffix}-{stamp}.log"
    sink_id = logger.add(str(path), level="DEBUG", enqueue=True)
    logger.info(f"Writing session logs to {path}")
    return LogSink(sink_id, path)


def stop_session_logging(sink: LogSink | int | None) -> None:
    """Detach a session log sink; later sessions must not write into it."""
    if sink is None:
        return
    sink_id = sink.id if isinstance(sink, LogSink) else sink
    try:
        logger.remove(sink_id)
    except ValueError:
        pass

"""Per-session log files shared by the cascade and live interview bots."""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from loguru import logger

from daily_room import room_name_from_url


@dataclass(frozen=True)
class LogSink:
    """A loguru sink and the file it writes to."""

    id: int
    path: Path


def setup_session_logging(room_url: str, suffix: str = "") -> LogSink:
    """Write one session to its own log file, including Pipecat metrics.

    Sessions share a process, so the sink keeps only records that carry this
    room's context. Without the filter every session writes every other
    session's lines into its file.
    """
    logs = Path("logs")
    logs.mkdir(exist_ok=True)
    room = room_name_from_url(room_url) or "session"
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = logs / f"{room}{suffix}-{stamp}.log"
    sink_id = logger.add(
        str(path),
        level="DEBUG",
        enqueue=True,
        filter=lambda record: record["extra"].get("session") == room,
    )
    logger.bind(session=room).info(f"Writing session logs to {path}")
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

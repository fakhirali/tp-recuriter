"""Daily room cleanup shared by the bot entrypoints."""

import os

import aiohttp
from loguru import logger
from pipecat.transports.daily.utils import DailyRESTHelper


def room_name_from_url(room_url: str | None) -> str | None:
    """Return the last path segment of a Daily room URL."""
    if not room_url:
        return None
    return room_url.rstrip("/").rsplit("/", 1)[-1] or None


async def delete_daily_room(room_url: str) -> None:
    """Delete a room created for this session, ending the call for everyone."""
    # An existing room supplied by the developer is not ours to delete.
    if os.getenv("DAILY_ROOM_URL"):
        return

    api_key = os.getenv("DAILY_API_KEY")
    if not api_key:
        return

    async with aiohttp.ClientSession() as session:
        helper = DailyRESTHelper(
            daily_api_key=api_key,
            daily_api_url=os.getenv("DAILY_API_URL", "https://api.daily.co/v1"),
            aiohttp_session=session,
        )
        room = helper.get_name_from_url(room_url)
        try:
            await helper.delete_room_by_url(room_url)
            logger.info(f"Deleted Daily room {room}")
        except Exception as e:
            logger.warning(f"Could not delete Daily room {room}: {e}")

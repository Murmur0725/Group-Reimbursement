import logging
import os

logger = logging.getLogger(__name__)

DEFAULT_ARCHIVE_PAGE_ID = "2d199adbdb7b808186e2c7c9663eb8a9"


def completed_board_move_enabled() -> bool:
    return os.getenv("ENABLE_STATUS8_MOVE_TO_COMPLETED", "1") != "0"


def get_done_status_name() -> str:
    return os.getenv("NOTION_DONE_STATUS_NAME", "done")


def get_archive_page_id() -> str:
    return os.getenv("NOTION_DONE_ARCHIVE_PAGE_ID", DEFAULT_ARCHIVE_PAGE_ID)


def is_done_status(status: str | None) -> bool:
    if not status:
        return False
    return status.strip().lower() == get_done_status_name().strip().lower()


def maybe_move_completed_board_record(
    data,
    page: dict | None,
    *,
    notion,
    archive_database_id: str | None,
) -> bool:
    """Cut a status-8+ row from the live board into「报销已完成记录」.

    Returns True when the local record should be marked archived.
    Move failures are logged and return False so the rest of sync can continue.
    """
    from app.notion_client import move_page_to_database, normalize_database_id
    from app.services.stale_records import is_completed_board_status

    if not completed_board_move_enabled():
        return False
    if not is_completed_board_status(getattr(data, "status", None)):
        return False
    if not archive_database_id:
        return False

    dest = normalize_database_id(archive_database_id)
    parent_id = ((page or {}).get("parent") or {}).get("database_id")
    if parent_id and normalize_database_id(parent_id) == dest:
        return True

    try:
        move_page_to_database(notion, data.notion_page_id, dest)
        logger.info(
            "Moved %s (%s) to completed archive board %s",
            getattr(data, "title", None) or data.notion_page_id,
            data.status,
            dest,
        )
        return True
    except Exception as exc:
        logger.warning(
            "Could not move %s to completed archive board: %s",
            data.notion_page_id,
            exc,
        )
        return False

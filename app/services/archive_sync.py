"""Import completed reimbursements from the Notion archive page database."""

from __future__ import annotations

import logging
import os
import re
from dataclasses import replace
from datetime import datetime
from threading import Lock

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import init_config, load_settings
from app.db.database import SessionLocal, init_db
from app.db.models import ReimbursementRecord, SyncRun
from app.notion_client import create_client, normalize_database_id, query_all_database_batches
from app.schemas.reimbursement import ReimbursementRecordData
from app.services.notion_archive import get_archive_page_id, is_done_status
from app.services.notion_sync import (
    apply_record_data,
    normalize_notion_page,
    sync_notion_reimbursements,
)
from app.services.record_domain import build_content_hash
from app.services.stale_records import is_reimbursed_status, status_step_number

logger = logging.getLogger(__name__)

_SYNC_LOCK = Lock()

COMPLETED_STATUS_NAME = "7-报销到账中（已制单）"
DEFAULT_COMPLETED_DATABASE_ID = "2d199adbdb7b80b08325f745982b1960"


def get_completed_archive_database_id() -> str:
    return os.getenv(
        "NOTION_COMPLETED_ARCHIVE_DATABASE_ID",
        DEFAULT_COMPLETED_DATABASE_ID,
    )


def resolve_completed_archive_database_id(notion) -> str:
    """Prefer the inline database on the「报销已完成记录」page, else the env fallback."""
    database_id = find_child_database_id(notion, get_archive_page_id())
    if not database_id:
        database_id = get_completed_archive_database_id()
    return normalize_database_id(database_id)


TITLE_COPY_SUFFIX_RE = re.compile(r"\s*[\(（]\d+[\)）]\s*$")


def is_empty_archive_row(data: ReimbursementRecordData) -> bool:
    has_title = bool((data.title or "").strip())
    has_amount = data.amount is not None
    return not has_title and not has_amount


def title_amount_key(title: str | None, amount: float | None) -> tuple[str, float]:
    normalized = TITLE_COPY_SUFFIX_RE.sub("", (title or "").strip()).strip().lower()
    return (normalized, round(float(amount or 0), 2))


def _status_rank(status: str | None) -> int | None:
    if is_done_status(status):
        return 100
    return status_step_number(status)


def keep_stronger_local_status(
    session: Session,
    data: ReimbursementRecordData,
) -> ReimbursementRecordData:
    """Keep a higher local status when the archive row has none or a lower one.

    The completed board often has no 状态 column. Import would otherwise stamp
    every moved row as step 7 and write a new version.
    """
    record = session.scalar(
        select(ReimbursementRecord).where(
            ReimbursementRecord.notion_page_id == data.notion_page_id
        )
    )
    if record is None or not record.status:
        return data
    existing_rank = _status_rank(record.status)
    incoming_rank = _status_rank(data.status)
    if existing_rank is None:
        return data
    if incoming_rank is not None and existing_rank <= incoming_rank:
        return data
    return mark_as_reimbursed(replace(data, status=record.status))


def mark_as_reimbursed(data: ReimbursementRecordData) -> ReimbursementRecordData:
    status = data.status if is_reimbursed_status(data.status) else COMPLETED_STATUS_NAME
    hash_payload = {
        "number": data.number,
        "title": data.title,
        "status": status,
        "amount": data.amount,
        "applicant": data.applicant,
        "reimbursed_to": data.reimbursed_to,
        "remark": data.remark,
        "attachments": [
            {
                "file_name": item.file_name,
                "file_type": item.file_type,
            }
            for item in data.attachments
        ],
    }
    return replace(
        data,
        status=status,
        content_hash=build_content_hash(hash_payload),
    )


def _event_date(data: ReimbursementRecordData, fallback: datetime):
    if data.notion_created_time is not None:
        return data.notion_created_time.date()
    return fallback.date()


def find_child_database_id(notion, page_id: str) -> str | None:
    next_cursor = None
    while True:
        kwargs = {"block_id": normalize_database_id(page_id)}
        if next_cursor:
            kwargs["start_cursor"] = next_cursor
        response = notion.blocks.children.list(**kwargs)
        for block in response.get("results", []):
            if block.get("type") == "child_database":
                return block.get("id")
        if not response.get("has_more"):
            return None
        next_cursor = response.get("next_cursor")


def existing_reimbursed_keys(session: Session) -> tuple[set[str], set[tuple[str, float]]]:
    page_ids: set[str] = set()
    title_amounts: set[tuple[str, float]] = set()
    records = session.scalars(select(ReimbursementRecord)).all()
    for record in records:
        page_ids.add(record.notion_page_id)
        if is_reimbursed_status(record.status):
            title_amounts.add(title_amount_key(record.title, record.amount))
    return page_ids, title_amounts


def sync_all_reimbursements(mode: str = "manual", settings=None, session_factory=None):
    """Sync the live reimbursement database, then the completed-archive database.

    Returns None when another sync is already running. Overlapping imports
    allocate the same version_no and hit the versions unique constraint.
    """
    if not _SYNC_LOCK.acquire(blocking=False):
        logger.info("Skip sync because another sync is already running")
        return None
    try:
        live_run = sync_notion_reimbursements(
            mode=mode,
            settings=settings,
            session_factory=session_factory,
        )
        archive_mode = "scheduled-archive" if mode == "scheduled" else "archive-completed"
        archive_run = sync_completed_archive(
            mode=archive_mode,
            settings=settings,
            session_factory=session_factory,
        )
        return live_run, archive_run
    finally:
        _SYNC_LOCK.release()


def sync_completed_archive(mode: str = "archive-completed", settings=None, session_factory=None):
    init_config()
    settings = settings or load_settings(mode_override="download")
    init_db()
    session_factory = session_factory or SessionLocal
    session = session_factory()
    now = datetime.utcnow()
    sync_run = SyncRun(mode=mode, started_at=now, status="running")
    session.add(sync_run)
    session.commit()
    session.refresh(sync_run)

    try:
        notion = create_client(settings.notion_token)
        database_id = resolve_completed_archive_database_id(notion)
        archive_settings = replace(settings, notion_page_id=normalize_database_id(database_id))
        page_ids, title_amounts = existing_reimbursed_keys(session)

        for batch in query_all_database_batches(archive_settings):
            sync_run.fetched_count += len(batch)
            for page in batch:
                data = keep_stronger_local_status(
                    session,
                    mark_as_reimbursed(normalize_notion_page(page, archive_settings)),
                )
                if is_empty_archive_row(data):
                    sync_run.unchanged_count += 1
                    continue
                key = title_amount_key(data.title, data.amount)
                if data.notion_page_id not in page_ids and key in title_amounts:
                    sync_run.unchanged_count += 1
                    continue
                event_date = _event_date(data, now)
                apply_record_data(session, data, sync_run, now, event_date)
                page_ids.add(data.notion_page_id)
                title_amounts.add(key)
                record = session.scalar(
                    select(ReimbursementRecord).where(
                        ReimbursementRecord.notion_page_id == data.notion_page_id
                    )
                )
                if record is not None:
                    record.is_archived = True

        sync_run.status = "success"
        sync_run.finished_at = datetime.utcnow()
        session.commit()
        logger.info(
            "Imported completed archive: fetched=%s created=%s updated=%s skipped=%s",
            sync_run.fetched_count,
            sync_run.created_count,
            sync_run.updated_count,
            sync_run.unchanged_count,
        )
        return sync_run
    except Exception as exc:
        logger.exception("Completed archive sync failed")
        session.rollback()
        failed_run = session.get(SyncRun, sync_run.id)
        if failed_run:
            failed_run.status = "failed"
            failed_run.error_message = str(exc)
            failed_run.finished_at = datetime.utcnow()
            session.commit()
        raise
    finally:
        session.close()

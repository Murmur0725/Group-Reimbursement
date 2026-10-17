"""Identify reimbursement records with no status progress for a while."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import ReimbursementRecord, ReimbursementStatusEvent
from app.services.notion_archive import get_done_status_name, is_done_status

DEFAULT_STALE_DAYS = 14
DEFAULT_STALE_STEPS = frozenset({4, 5, 6, 7})
REIMBURSED_MIN_STEP = 7
LIST_MAX_STEP = 7
COMPLETED_BOARD_MIN_STEP = 8


@dataclass(frozen=True)
class StaleRecordItem:
    record: ReimbursementRecord
    last_progress_date: date
    stale_days: int
    status_step: int


def get_stale_warning_days() -> int:
    raw = os.getenv("STALE_WARNING_DAYS", str(DEFAULT_STALE_DAYS)).strip()
    try:
        days = int(raw)
    except ValueError:
        return DEFAULT_STALE_DAYS
    return days if days > 0 else DEFAULT_STALE_DAYS


def get_stale_warning_steps() -> frozenset[int]:
    raw = os.getenv("STALE_WARNING_STEPS", "4,5,6,7")
    steps: set[int] = set()
    for item in raw.split(","):
        text = item.strip()
        if not text:
            continue
        try:
            steps.add(int(text))
        except ValueError:
            continue
    return frozenset(steps) if steps else DEFAULT_STALE_STEPS


def format_stale_warning_steps(steps: frozenset[int] | None = None) -> str:
    values = sorted(steps if steps is not None else get_stale_warning_steps())
    if not values:
        return ""
    consecutive = values == list(range(values[0], values[-1] + 1))
    if consecutive and len(values) > 1:
        return f"{values[0]}–{values[-1]}"
    return "、".join(str(value) for value in values)


def get_stale_excluded_statuses() -> frozenset[str]:
    names = {get_done_status_name().strip().lower()}
    extra = os.getenv("STALE_EXCLUDED_STATUSES", "")
    for item in extra.split(","):
        name = item.strip().lower()
        if name:
            names.add(name)
    names.discard("")
    return frozenset(names)


def status_step_number(status: str | None) -> int | None:
    if not status or "-" not in status:
        return None
    prefix = status.split("-", 1)[0].strip()
    if not prefix.isdigit():
        return None
    return int(prefix)


def is_reimbursed_status(status: str | None) -> bool:
    """Status 7+ (and done) means reimbursement is finished."""
    if not status:
        return False
    if is_done_status(status):
        return True
    step = status_step_number(status)
    return step is not None and step >= REIMBURSED_MIN_STEP


def is_hidden_from_record_list(status: str | None) -> bool:
    """Hide 8+ and done from /records; status 7 stays visible."""
    if not status:
        return False
    if is_done_status(status):
        return True
    step = status_step_number(status)
    return step is not None and step > LIST_MAX_STEP


def is_completed_board_status(status: str | None) -> bool:
    """Status 8+ belongs on the Notion「报销已完成记录」board."""
    step = status_step_number(status)
    return step is not None and step >= COMPLETED_BOARD_MIN_STEP


def _as_date(value: date | datetime | None) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    return value


def _last_progress_date(
    record: ReimbursementRecord,
    latest_status_dates: dict[str, date],
) -> date | None:
    last_date = latest_status_dates.get(record.notion_page_id)
    if last_date is not None:
        return _as_date(last_date)
    return _as_date(record.first_synced_at) or _as_date(record.notion_created_time)


def _is_excluded_status(status: str | None, excluded: frozenset[str]) -> bool:
    if not status:
        return False
    return status.strip().lower() in excluded


def get_stale_records(
    session: Session,
    *,
    stale_days: int | None = None,
    as_of: date | None = None,
    excluded_statuses: frozenset[str] | None = None,
    warning_steps: frozenset[int] | None = None,
) -> list[StaleRecordItem]:
    threshold = stale_days if stale_days is not None else get_stale_warning_days()
    today = as_of or date.today()
    excluded = excluded_statuses if excluded_statuses is not None else get_stale_excluded_statuses()
    watched_steps = warning_steps if warning_steps is not None else get_stale_warning_steps()

    records = session.scalars(
        select(ReimbursementRecord).where(ReimbursementRecord.is_archived.is_(False))
    ).all()
    latest_event_rows = session.execute(
        select(
            ReimbursementStatusEvent.notion_page_id,
            func.max(ReimbursementStatusEvent.changed_date),
        ).group_by(ReimbursementStatusEvent.notion_page_id)
    ).all()
    latest_status_dates = {
        notion_page_id: latest_date
        for notion_page_id, latest_date in latest_event_rows
        if latest_date is not None
    }

    stale: list[StaleRecordItem] = []
    for record in records:
        if is_hidden_from_record_list(record.status):
            continue
        step = status_step_number(record.status)
        if step not in watched_steps:
            continue
        if _is_excluded_status(record.status, excluded):
            continue
        last_progress_date = _last_progress_date(record, latest_status_dates)
        if last_progress_date is None:
            continue
        idle_days = (today - last_progress_date).days
        if idle_days >= threshold:
            stale.append(
                StaleRecordItem(
                    record=record,
                    last_progress_date=last_progress_date,
                    stale_days=idle_days,
                    status_step=step,
                )
            )

    stale.sort(
        key=lambda item: (
            item.status_step,
            item.record.status or "",
            -item.stale_days,
            item.record.number or "",
            item.record.title or "",
        )
    )
    return stale


def count_stale_records(
    session: Session,
    *,
    stale_days: int | None = None,
    as_of: date | None = None,
    excluded_statuses: frozenset[str] | None = None,
    warning_steps: frozenset[int] | None = None,
) -> int:
    return len(
        get_stale_records(
            session,
            stale_days=stale_days,
            as_of=as_of,
            excluded_statuses=excluded_statuses,
            warning_steps=warning_steps,
        )
    )

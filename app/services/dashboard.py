from datetime import date, timedelta

from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from app.db.models import (
    ReimbursementRecord,
    ReimbursementStatus,
    ReimbursementStatusEvent,
    SyncRun,
)
from app.services.record_queries import in_progress_records_filter
from app.services.stale_records import (
    count_stale_records,
    format_stale_warning_steps,
    get_stale_warning_days,
    is_reimbursed_status,
)


def reimbursed_status_names(session: Session) -> list[str]:
    names = set(session.scalars(select(ReimbursementStatus.status_name)).all())
    names.update(session.scalars(select(ReimbursementStatusEvent.new_status).distinct()).all())
    return sorted(name for name in names if is_reimbursed_status(name))


def get_reimbursed_history(session: Session, *, recent_limit: int = 20):
    status_names = reimbursed_status_names(session)
    if not status_names:
        return {
            "count": 0,
            "amount": 0.0,
            "month_rows": [],
            "month_max_amount": 0.0,
            "month_max_count": 0,
            "recent": [],
        }

    first_rows = session.execute(
        select(
            ReimbursementStatusEvent.notion_page_id,
            func.min(ReimbursementStatusEvent.changed_date),
        )
        .where(ReimbursementStatusEvent.new_status.in_(status_names))
        .group_by(ReimbursementStatusEvent.notion_page_id)
    ).all()
    first_dates = {
        notion_page_id: first_date
        for notion_page_id, first_date in first_rows
        if notion_page_id and first_date is not None
    }
    if not first_dates:
        return {
            "count": 0,
            "amount": 0.0,
            "month_rows": [],
            "month_max_amount": 0.0,
            "month_max_count": 0,
            "recent": [],
        }

    records = session.scalars(
        select(ReimbursementRecord).where(
            ReimbursementRecord.notion_page_id.in_(first_dates.keys())
        )
    ).all()
    record_map = {record.notion_page_id: record for record in records}

    month_totals: dict[str, list[float | int]] = {}
    recent_items = []
    total_amount = 0.0
    for notion_page_id, reimbursed_on in first_dates.items():
        record = record_map.get(notion_page_id)
        amount = float(record.amount) if record is not None and record.amount is not None else 0.0
        total_amount += amount
        month_key = reimbursed_on.strftime("%Y-%m")
        bucket = month_totals.setdefault(month_key, [0, 0.0])
        bucket[0] += 1
        bucket[1] += amount
        recent_items.append(
            {
                "record": record,
                "reimbursed_on": reimbursed_on,
                "amount": amount,
            }
        )

    recent_items.sort(key=lambda item: (item["reimbursed_on"], item["record"].title if item["record"] else ""), reverse=True)
    month_rows = [
        (month, count, amount)
        for month, (count, amount) in sorted(month_totals.items(), reverse=True)
    ]
    month_max_amount = max((row[2] for row in month_rows), default=0.0)
    month_max_count = max((row[1] for row in month_rows), default=0)
    return {
        "count": len(first_dates),
        "amount": total_amount,
        "month_rows": month_rows,
        "month_max_amount": month_max_amount,
        "month_max_count": month_max_count,
        "recent": recent_items[:recent_limit],
    }


def get_dashboard_summary(session: Session):
    total_records = session.scalar(
        select(func.count()).select_from(ReimbursementRecord).where(
            in_progress_records_filter()
        )
    ) or 0
    total_amount = session.scalar(
        select(func.coalesce(func.sum(ReimbursementRecord.amount), 0)).where(
            in_progress_records_filter()
        )
    ) or 0
    recent_sync = session.scalar(select(SyncRun).order_by(desc(SyncRun.started_at)).limit(1))
    recent_events = session.scalar(
        select(func.count()).select_from(ReimbursementStatusEvent).where(
            ReimbursementStatusEvent.changed_date >= date.today() - timedelta(days=7)
        )
    ) or 0
    status_rows = session.execute(
        select(
            ReimbursementRecord.status,
            func.count(ReimbursementRecord.id),
            func.coalesce(func.sum(ReimbursementRecord.amount), 0),
        )
        .where(in_progress_records_filter())
        .group_by(ReimbursementRecord.status)
        .order_by(ReimbursementRecord.status)
    ).all()
    status_max_count = max((row[1] for row in status_rows), default=0)
    reimbursed = get_reimbursed_history(session)
    return {
        "total_records": total_records,
        "total_amount": float(total_amount),
        "recent_sync": recent_sync,
        "recent_events": recent_events,
        "stale_count": count_stale_records(session),
        "stale_days": get_stale_warning_days(),
        "stale_steps_label": format_stale_warning_steps(),
        "status_rows": status_rows,
        "status_max_count": status_max_count,
        "reimbursed": reimbursed,
    }


from sqlalchemy import Integer, and_, cast, desc, func, or_, select
from sqlalchemy.orm import Session

from app.db.models import ReimbursementRecord
from app.services.notion_archive import get_done_status_name
from app.services.stale_records import LIST_MAX_STEP, REIMBURSED_MIN_STEP


def status_step_sql():
    return cast(
        func.substr(
            ReimbursementRecord.status,
            1,
            func.instr(ReimbursementRecord.status, "-") - 1,
        ),
        Integer,
    )


def _status_step_filter(max_inclusive_step: int):
    status_number = status_step_sql()
    done_name = get_done_status_name().strip().lower()
    return and_(
        ReimbursementRecord.is_archived.is_(False),
        func.lower(func.coalesce(ReimbursementRecord.status, "")) != done_name,
        or_(
            ReimbursementRecord.status.is_(None),
            ReimbursementRecord.status == "",
            func.instr(ReimbursementRecord.status, "-") <= 0,
            and_(
                func.instr(ReimbursementRecord.status, "-") > 0,
                status_number <= max_inclusive_step,
            ),
        ),
    )


INVOICE_NUMBER_MIN_STEP = 2


def records_from_status_step_filter(min_step: int = INVOICE_NUMBER_MIN_STEP):
    """Live-board rows from status 2 up to, but not including, reimbursed status 7+.

    Archived and done rows live on the completed board, not the open reimbursement page.
    """
    status_number = status_step_sql()
    done_name = get_done_status_name().strip().lower()
    return and_(
        ReimbursementRecord.is_archived.is_(False),
        func.lower(func.coalesce(ReimbursementRecord.status, "")) != done_name,
        func.instr(ReimbursementRecord.status, "-") > 0,
        status_number >= min_step,
        status_number < REIMBURSED_MIN_STEP,
    )


def open_records_filter():
    """Records shown on /records: not archived, not done, status step <= 7."""
    return _status_step_filter(LIST_MAX_STEP)


def in_progress_records_filter():
    """Dashboard working queue: not archived, not done, status step < 7."""
    return _status_step_filter(REIMBURSED_MIN_STEP - 1)


def build_records_query(
    status: str | None = None,
    applicant: str | None = None,
    reimbursed_to: str | None = None,
    q: str | None = None,
    amount: float | None = None,
    tolerance: float = 0,
):
    query = select(ReimbursementRecord).where(open_records_filter())
    if status:
        query = query.where(ReimbursementRecord.status == status)
    if applicant:
        query = query.where(ReimbursementRecord.applicant == applicant)
    if reimbursed_to:
        query = query.where(ReimbursementRecord.reimbursed_to == reimbursed_to)
    if q:
        pattern = f"%{q}%"
        query = query.where(
            ReimbursementRecord.title.like(pattern)
            | ReimbursementRecord.number.like(pattern)
            | ReimbursementRecord.business_number.like(pattern)
        )

    status_number = status_step_sql()
    if amount is not None:
        difference = func.abs(ReimbursementRecord.amount - amount)
        query = query.where(
            ReimbursementRecord.amount.is_not(None),
            ReimbursementRecord.amount >= amount - tolerance,
            ReimbursementRecord.amount <= amount + tolerance,
        )
        return query.order_by(
            difference.asc(),
            desc(status_number),
            desc(ReimbursementRecord.last_synced_at),
        )

    return query.order_by(desc(status_number), desc(ReimbursementRecord.last_synced_at))


def get_records_from_status_step(
    session: Session,
    min_step: int = INVOICE_NUMBER_MIN_STEP,
):
    """Open-page records from status step 2 through 6. Status 7+ is already reimbursed."""
    status_number = status_step_sql()
    return session.scalars(
        select(ReimbursementRecord)
        .where(records_from_status_step_filter(min_step))
        .order_by(desc(status_number), desc(ReimbursementRecord.last_synced_at))
    ).all()


def records_missing_number_filter(
    min_step: int = INVOICE_NUMBER_MIN_STEP,
    max_step: int = LIST_MAX_STEP,
):
    """Live-board rows from step 2 through 7 whose invoice number is still empty."""
    status_number = status_step_sql()
    done_name = get_done_status_name().strip().lower()
    return and_(
        ReimbursementRecord.is_archived.is_(False),
        func.lower(func.coalesce(ReimbursementRecord.status, "")) != done_name,
        func.instr(ReimbursementRecord.status, "-") > 0,
        status_number >= min_step,
        status_number <= max_step,
        or_(
            ReimbursementRecord.number.is_(None),
            func.trim(ReimbursementRecord.number) == "",
        ),
    )


def get_records_missing_number(
    session: Session,
    min_step: int = INVOICE_NUMBER_MIN_STEP,
    max_step: int = LIST_MAX_STEP,
):
    """Records visible on /records that still have no invoice number, including status 7."""
    status_number = status_step_sql()
    return session.scalars(
        select(ReimbursementRecord)
        .where(records_missing_number_filter(min_step, max_step))
        .order_by(desc(status_number), desc(ReimbursementRecord.last_synced_at))
    ).all()


def get_filtered_records(
    session: Session,
    status: str | None = None,
    applicant: str | None = None,
    reimbursed_to: str | None = None,
    q: str | None = None,
    amount: float | None = None,
    tolerance: float = 0,
):
    return session.scalars(
        build_records_query(
            status=status,
            applicant=applicant,
            reimbursed_to=reimbursed_to,
            q=q,
            amount=amount,
            tolerance=tolerance,
        )
    ).all()


def search_by_amount(session: Session, amount: float, tolerance: float = 0):
    """Amount search ordered by absolute distance to the target amount."""
    return get_filtered_records(session, amount=amount, tolerance=tolerance)

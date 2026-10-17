from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.db.models import ReimbursementStatus
from app.services.stale_records import (
    format_stale_warning_steps,
    get_stale_records,
    get_stale_warning_days,
)
from app.services.warning_export import (
    content_disposition,
    create_export_job,
    get_export_job,
    get_export_job_file,
    run_export_job,
    selected_stale_items,
)
from app.web.templates import templates

router = APIRouter(prefix="/warnings")


@router.get("")
def warnings_list(request: Request, db: Session = Depends(get_db)):
    stale_days = get_stale_warning_days()
    items = get_stale_records(db, stale_days=stale_days)
    statuses = db.scalars(
        select(ReimbursementStatus).order_by(
            ReimbursementStatus.sort_order.is_(None),
            ReimbursementStatus.sort_order,
            ReimbursementStatus.status_name,
        )
    ).all()
    return templates.TemplateResponse(
        request,
        "warnings.html",
        {
            "items": items,
            "stale_days": stale_days,
            "stale_steps_label": format_stale_warning_steps(),
            "statuses": statuses,
        },
    )


@router.post("/export-excel")
def start_export_warnings_excel(
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    notion_page_ids: list[str] = Form(default=[]),
):
    selected = [value.strip() for value in notion_page_ids if value and value.strip()]
    items = selected_stale_items(db, selected)
    if not items:
        raise HTTPException(status_code=400, detail="请先勾选要导出的报销单")

    job = create_export_job(len(items))
    background_tasks.add_task(run_export_job, job["id"], selected)
    return job


@router.get("/export-jobs/{job_id}")
def export_job_status(job_id: str):
    try:
        return get_export_job(job_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="导出任务不存在") from exc


@router.get("/export-jobs/{job_id}/file")
def download_export_job_file(job_id: str):
    try:
        content, filename = get_export_job_file(job_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="导出文件不存在") from exc
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": content_disposition(filename)},
    )

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.db.models import SyncRun
from app.services.archive_sync import sync_all_reimbursements
from app.web.templates import templates

router = APIRouter(prefix="/sync")


@router.get("")
def sync_page(request: Request, db: Session = Depends(get_db)):
    runs = db.scalars(select(SyncRun).order_by(desc(SyncRun.started_at)).limit(50)).all()
    return templates.TemplateResponse(
        request,
        "sync_runs.html",
        {"runs": runs, "sync_skipped": request.query_params.get("skipped") == "1"},
    )


@router.post("/run")
def run_sync():
    result = sync_all_reimbursements(mode="manual")
    if result is None:
        return RedirectResponse("/sync?skipped=1", status_code=303)
    return RedirectResponse("/sync", status_code=303)

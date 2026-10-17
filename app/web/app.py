from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.config import ensure_data_directories, init_config, load_settings
from app.db.database import init_db
from app.web import (
    routes_actions,
    routes_dashboard,
    routes_downloads,
    routes_records,
    routes_sync,
    routes_warnings,
)

BASE_DIR = Path(__file__).resolve().parent


def create_app() -> FastAPI:
    init_config()
    ensure_data_directories(load_settings())
    init_db()
    app = FastAPI(title="Notion 报销后台")
    app.mount(
        "/static",
        StaticFiles(directory=BASE_DIR / "static"),
        name="static",
    )

    app.include_router(routes_dashboard.router)
    app.include_router(routes_records.router)
    app.include_router(routes_warnings.router)
    app.include_router(routes_sync.router)
    app.include_router(routes_actions.router)
    app.include_router(routes_downloads.router)

    return app


app = create_app()

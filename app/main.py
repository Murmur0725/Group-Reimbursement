"""Web-only entry point for the local reimbursement backend."""

from app.logging_config import setup_logging


def run_web_server(host: str = "127.0.0.1", port: int = 8000) -> int:
    """Start the FastAPI app with uvicorn."""
    try:
        import uvicorn
    except ModuleNotFoundError:
        print("[ERROR] Missing dependency: uvicorn")
        print("Install dependencies with:")
        print("  uv sync")
        return 1

    print(f"Starting web server at http://{host}:{port} ...", flush=True)
    print("First launch may take a while if the project is on iCloud.", flush=True)
    uvicorn.run("app.web.app:app", host=host, port=port, log_level="info")
    return 0


def main(argv=None) -> int:
    """Keep one entry point: start the web backend."""
    setup_logging()
    return run_web_server()


if __name__ == "__main__":
    raise SystemExit(main())

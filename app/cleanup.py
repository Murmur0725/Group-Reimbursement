import logging
import shutil
from pathlib import Path

from app.config import DATA_DIR

logger = logging.getLogger(__name__)


def clear_data_subdirs(data_dir: Path = DATA_DIR) -> int:
    """Clear the contents of every data/ subdirectory, keeping the database file."""
    if not data_dir.exists():
        return 0

    removed_count = 0
    for directory in sorted(path for path in data_dir.iterdir() if path.is_dir()):
        for item in sorted(directory.iterdir()):
            try:
                if item.is_dir():
                    shutil.rmtree(item)
                else:
                    item.unlink()
                removed_count += 1
            except Exception as exc:
                logger.error("Could not delete %s: %s", item, exc)
    return removed_count

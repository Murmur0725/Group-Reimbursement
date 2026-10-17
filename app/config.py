import os
import re
from dataclasses import dataclass, field
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DOWNLOAD_DIR = DATA_DIR / "downloads"
OUTPUT_DIR = DATA_DIR / "output_pdfs"
FAPIAO_DIR = DATA_DIR / "fapiao"

DEFAULT_PDF_SOURCE_STATUS = "3-打印出来"
DEFAULT_PDF_TARGET_STATUS = "4-转交学院财务"
DEFAULT_INTAKE_SOURCE_STATUS = "2-申请入库清单中"

# Notion page IDs are 32 hex characters, optionally hyphenated as UUIDv4.
_NOTION_ID_RE = re.compile(r"^[0-9a-f]{32}$", re.IGNORECASE)
_NOTION_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Settings:
    notion_token: str
    notion_page_id: str
    pdf_source_status: str
    pdf_target_status: str
    intake_source_status: str
    status_property_name: str
    number_property_name: str
    business_number_property_name: str
    name_property_name: str
    amount_property_name: str
    applicant_property_name: str
    reimburse_to_property_name: str
    remark_property_name: str
    files_property_name: str
    base_dir: Path = BASE_DIR
    data_dir: Path = DATA_DIR
    download_dir: Path = DOWNLOAD_DIR
    output_dir: Path = OUTPUT_DIR
    fapiao_dir: Path = FAPIAO_DIR
    # Collected validation warnings that are not fatal.
    warnings: list[str] = field(default_factory=list)

    def validate(self) -> "Settings":
        """Validate this settings instance and return it (with warnings appended)."""
        warnings: list[str] = []

        if not _NOTION_ID_RE.match(self.notion_page_id) and not _NOTION_UUID_RE.match(
            self.notion_page_id
        ):
            warnings.append(
                f"NOTION_PAGE_ID '{self.notion_page_id}' does not look like "
                "a valid Notion database ID (expected 32 hex chars or UUID)."
            )

        if not self.fapiao_dir.exists():
            warnings.append(
                f"FAPIAO_DIR '{self.fapiao_dir}' does not exist yet — it will be created."
            )

        for label, value in (
            ("PDF_SOURCE_STATUS", self.pdf_source_status),
            ("PDF_TARGET_STATUS", self.pdf_target_status),
            ("INTAKE_SOURCE_STATUS", self.intake_source_status),
        ):
            if not value:
                warnings.append(f"{label} is empty; the related batch operation will fail.")

        # Return a new instance with warnings baked in (frozen dataclass).
        object.__setattr__(self, "warnings", warnings)
        return self


def init_config():
    """Load environment variables from the project root .env file.

    This should be called once at application entry points before
    ``load_settings()`` is used.
    """
    from dotenv import load_dotenv

    load_dotenv(BASE_DIR / ".env", override=True)


def _first_env(*names: str, default: str) -> str:
    for name in names:
        value = os.getenv(name)
        if value is not None and value.strip():
            return value.strip()
    return default


def load_settings() -> Settings:
    notion_token = os.getenv("NOTION_TOKEN")
    notion_page_id = os.getenv("NOTION_PAGE_ID")

    if not notion_token or not notion_page_id:
        raise ValueError("Please set NOTION_TOKEN and NOTION_PAGE_ID in .env file")

    # New explicit keys take priority; old MODE-era keys are read as a
    # one-time migration fallback so existing .env files keep working.
    pdf_source_status = _first_env(
        "PDF_SOURCE_STATUS",
        "STATUS_TO_PROCESS_PDF",
        "STATUS_TO_PROCESS",
        default=DEFAULT_PDF_SOURCE_STATUS,
    )
    pdf_target_status = _first_env(
        "PDF_TARGET_STATUS",
        "STATUS_PROCESSED",
        default=DEFAULT_PDF_TARGET_STATUS,
    )
    intake_source_status = _first_env(
        "INTAKE_SOURCE_STATUS",
        "STATUS_TO_PROCESS_FAPIAO",
        "STATUS_TO_PROCESS",
        default=DEFAULT_INTAKE_SOURCE_STATUS,
    )

    return Settings(
        notion_token=notion_token,
        notion_page_id=notion_page_id,
        pdf_source_status=pdf_source_status,
        pdf_target_status=pdf_target_status,
        intake_source_status=intake_source_status,
        status_property_name=os.getenv("STATUS_PROPERTY_NAME", "状态"),
        # Actual Notion property name; the UI calls this value 发票号.
        number_property_name=os.getenv("NUMBER_PROPERTY_NAME", "发票"),
        business_number_property_name=os.getenv("BUSINESS_NUMBER_PROPERTY_NAME", "业务编号"),
        name_property_name=os.getenv("NAME_PROPERTY_NAME", "名称"),
        amount_property_name=os.getenv("AMOUNT_PROPERTY_NAME", "金额"),
        applicant_property_name=os.getenv("APPLICANT_PROPERTY_NAME", "申请人"),
        reimburse_to_property_name=os.getenv("REIMBURSE_TO_PROPERTY_NAME", "报销给谁"),
        remark_property_name=os.getenv("REMARK_PROPERTY_NAME", "备注"),
        files_property_name=os.getenv("FILES_PROPERTY_NAME", "文件和媒体"),
        fapiao_dir=Path(os.getenv("FAPIAO_DIR", str(FAPIAO_DIR))),
    ).validate()


def ensure_data_directories(settings: Settings) -> None:
    settings.download_dir.mkdir(parents=True, exist_ok=True)
    settings.output_dir.mkdir(parents=True, exist_ok=True)
    settings.fapiao_dir.mkdir(parents=True, exist_ok=True)

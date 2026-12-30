import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

US_MARKETS = {"NYSE": "XNYS", "NASDAQ": "XNAS"}
MARKETS = ("NSE", "BSE", *US_MARKETS)
BUCKETS = ("5%", "10%", "15%", "20%", "25%+")
MAX_ARCHIVE_BYTES = 16 * 1024 * 1024
MAX_CSV_BYTES = 64 * 1024 * 1024
NSE_ARCHIVE_URL = "https://archives.nseindia.com/content/cm/{filename}"
BSE_ARCHIVE_URL = "https://www.bseindia.com/download/BhavCopy/Equity/{csv_filename}"


def local_archive_directory() -> Path | None:
    directory = os.getenv("STOCK_RUSH_ARCHIVES")
    return Path(directory) if directory else None


def load_massive_api_key() -> str | None:
    names = ("MASSIVE_API_KEY", "POLYGON_API_KEY")
    for name in names:
        value = os.getenv(name, "").strip()
        if value:
            return value

    env_path = Path(__file__).with_name(".env")
    values = dotenv_values(env_path, interpolate=False, encoding="utf-8-sig")
    for name in names:
        value = (values.get(name) or "").strip()
        if value:
            return value
    return None


def load_sec_user_agent() -> str | None:
    """Read the EDGAR identification string without exposing it in source health."""
    full_name = "FINNEWS_SEC_USER_AGENT"
    contact_name = "FINNEWS_SEC_CONTACT"
    full = os.getenv(full_name, "").strip()
    contact = os.getenv(contact_name, "").strip()
    if not full and not contact:
        path = Path(__file__).with_name(".env")
        values = dotenv_values(path, interpolate=False, encoding="utf-8-sig")
        full = (values.get(full_name) or "").strip()
        contact = (values.get(contact_name) or "").strip()
    email = r"[A-Za-z0-9.!#$%&'*+/=?^_{}|~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+"
    if not full:
        full = contact
    if re.fullmatch(email, full):
        full = f"Stock Rush FinNEWS {full}"
    if (
        0 < len(full) <= 256
        and all(" " <= character <= "~" for character in full)
        and re.search(rf"(?:^|[ <(]){email}(?:$|[ >)])", full)
    ):
        return full
    return None


@dataclass(frozen=True)
class Settings:
    archive_dir: Path | None = field(default_factory=local_archive_directory)
    nse_url: str | None = field(default_factory=lambda: os.getenv("STOCK_RUSH_NSE_URL", NSE_ARCHIVE_URL))
    bse_url: str | None = field(default_factory=lambda: os.getenv("STOCK_RUSH_BSE_URL", BSE_ARCHIVE_URL))
    nse_metadata_url: str | None = field(default_factory=lambda: os.getenv("STOCK_RUSH_NSE_METADATA_URL"))
    bse_metadata_url: str | None = field(default_factory=lambda: os.getenv("STOCK_RUSH_BSE_METADATA_URL"))
    massive_api_key: str | None = field(default_factory=load_massive_api_key, repr=False)
    yahoo_enabled: bool = field(
        default_factory=lambda: os.getenv("STOCK_RUSH_YAHOO") == "1"
    )
    yahoo_budget: int = 10

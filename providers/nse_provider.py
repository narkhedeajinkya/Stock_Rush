from datetime import date
import logging
from urllib.parse import urlsplit

from config import NSE_ARCHIVE_MIRRORS, NSE_ARCHIVE_URL
from providers.base_provider import Archive, ArchiveError, ArchiveMissing, ExchangeProvider

OFFICIAL_ARCHIVES = (NSE_ARCHIVE_URL, *NSE_ARCHIVE_MIRRORS)
OFFICIAL_ARCHIVE_HOSTS = {urlsplit(url).hostname for url in OFFICIAL_ARCHIVES}
LOGGER = logging.getLogger(__name__)


class NSEProvider(ExchangeProvider):
    market = "NSE"

    def _download_headers(self, hostname: str) -> dict[str, str]:
        if hostname in OFFICIAL_ARCHIVE_HOSTS:
            return {"User-Agent": "Mozilla/5.0 (compatible; StockRush/1.0)"}
        return {}

    def _load_remote(self, day: date, name: str) -> Archive:
        if self.url_template not in OFFICIAL_ARCHIVES:
            return super()._load_remote(day, name)

        attempts = (self.url_template, *(url for url in OFFICIAL_ARCHIVES if url != self.url_template))
        failures = []
        for url in attempts:
            try:
                return self._load_archive_url(day, name, url, timeout=(4, 9), retry_limit=1)
            except ArchiveError as error:
                failures.append((urlsplit(url).hostname, error))

        details = " ".join(f"{host}: {error}" for host, error in failures)
        message = f"NSE final Bhavcopy unavailable for {day}. {details}"
        if all(isinstance(error, ArchiveMissing) for _, error in failures):
            raise ArchiveMissing(message)
        LOGGER.warning("%s", message)
        raise ArchiveError(message)

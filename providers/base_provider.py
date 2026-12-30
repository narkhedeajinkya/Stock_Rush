import io
from abc import ABC
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import BadZipFile, ZipFile

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util import Retry

from config import MAX_ARCHIVE_BYTES, MAX_CSV_BYTES


class ArchiveError(Exception):
    """The archive or its contents could not be used."""


class ArchiveMissing(ArchiveError):
    """No final archive was found at the configured sources."""


@dataclass(frozen=True)
class Archive:
    frame: pd.DataFrame
    source: str


def read_csv(payload: bytes) -> pd.DataFrame:
    try:
        frame = pd.read_csv(io.BytesIO(payload), dtype=str, keep_default_na=False,
                            encoding="utf-8-sig")
    except (ValueError, UnicodeError) as exc:
        raise ArchiveError("CSV is unreadable.") from exc
    frame.columns = frame.columns.str.strip()
    if frame.columns.duplicated().any():
        raise ArchiveError("CSV contains duplicate columns.")
    return frame


def unpack(payload: bytes, csv_name: str) -> pd.DataFrame:
    try:
        with ZipFile(io.BytesIO(payload)) as archive:
            entries = [entry for entry in archive.infolist() if not entry.is_dir()]
            if len(entries) != 1 or entries[0].filename.casefold() != csv_name.casefold():
                raise ArchiveError("ZIP must contain the expected final CSV.")
            if entries[0].file_size > MAX_CSV_BYTES:
                raise ArchiveError("The expanded CSV exceeds the size limit.")
            with archive.open(entries[0]) as csv:
                data = csv.read(MAX_CSV_BYTES + 1)
            if len(data) > MAX_CSV_BYTES:
                raise ArchiveError("The expanded CSV exceeds the size limit.")
            return read_csv(data)
    except (BadZipFile, NotImplementedError, RuntimeError, OSError) as exc:
        raise ArchiveError("The archive is not a readable ZIP.") from exc


class ExchangeProvider(ABC):
    market: str

    def __init__(self, root: Path | None, url_template: str | None, metadata_url: str | None = None):
        self.root = root / self.market if root is not None else None
        self.url_template = url_template
        self.metadata_url = metadata_url

    def filename(self, day: date) -> str:
        return f"BhavCopy_{self.market}_CM_0_0_0_{day:%Y%m%d}_F_0000.csv.zip"

    def _download_headers(self, hostname: str) -> dict[str, str]:
        return {}

    def _download(
        self, day: date, name: str, template: str | None, size_limit: int,
        *, timeout: tuple[int, int] = (5, 15), retry_limit: int = 2,
    ) -> bytes:
        if not template:
            raise ArchiveMissing(f"No {self.market} source supplied {name} for {day}.")
        try:
            url = template.format(
                filename=name, csv_filename=name.removesuffix(".csv.zip") + ".CSV",
                date=day.isoformat(), yyyymmdd=day.strftime("%Y%m%d"),
            )
            endpoint = urlsplit(url)
        except (ValueError, KeyError, IndexError) as exc:
            raise ArchiveError("The configured archive URL template is invalid.") from exc
        if endpoint.scheme != "https" or not endpoint.hostname or endpoint.username:
            raise ArchiveError("The archive feed must use an HTTPS URL without inline credentials.")
        retry = Retry(total=retry_limit, backoff_factor=0.4, status_forcelist=(429, 500, 502, 503, 504),
                      allowed_methods={"GET"}, respect_retry_after_header=False, raise_on_status=False)
        try:
            with requests.Session() as client:
                client.mount("https://", HTTPAdapter(max_retries=retry))
                with client.get(url, headers=self._download_headers(endpoint.hostname),
                                stream=True, timeout=timeout, allow_redirects=False) as response:
                    if response.status_code in (404, 410):
                        raise ArchiveMissing(f"The {self.market} feed has no {name} file for {day}.")
                    if response.status_code != 200:
                        raise ArchiveError(f"The {self.market} feed returned HTTP {response.status_code}.")
                    payload = bytearray()
                    for chunk in response.iter_content(chunk_size=65536):
                        payload.extend(chunk)
                        if len(payload) > size_limit:
                            raise ArchiveError("The downloaded file exceeds the size limit.")
                    if not payload:
                        raise ArchiveMissing(f"The {self.market} feed returned an empty file for {day}.")
                    return bytes(payload)
        except requests.RequestException as exc:
            raise ArchiveError(f"The {self.market} archive feed could not be reached.") from exc

    def _local_file(self, name: str, size_limit: int) -> bytes | None:
        if self.root is None:
            return None
        try:
            with (self.root / name).open("rb") as file:
                return file.read(size_limit + 1)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise ArchiveError(f"The local {self.market} file {name} could not be read.") from exc

    def load(self, day: date) -> Archive:
        name = self.filename(day)
        payload = self._local_file(name, MAX_ARCHIVE_BYTES)
        if payload is None:
            return self._load_remote(day, name)
        if len(payload) > MAX_ARCHIVE_BYTES:
            raise ArchiveError("The archive exceeds the size limit.")
        frame = unpack(payload, name.removesuffix(".zip"))
        self._validate(frame, day)
        return Archive(frame, f"{self.market} local archive / {name}")

    def _load_remote(self, day: date, name: str) -> Archive:
        return self._load_archive_url(day, name, self.url_template)

    def _load_archive_url(
        self, day: date, name: str, template: str | None,
        *, timeout: tuple[int, int] = (5, 15), retry_limit: int = 2,
    ) -> Archive:
        payload = self._download(day, name, template, MAX_CSV_BYTES, timeout=timeout, retry_limit=retry_limit)
        if payload.startswith(b"PK"):
            if len(payload) > MAX_ARCHIVE_BYTES:
                raise ArchiveError("The archive exceeds the size limit.")
            frame = unpack(payload, name.removesuffix(".zip"))
        else:
            frame = read_csv(payload)
        self._validate(frame, day)
        return Archive(frame, f"{self.market} HTTPS feed / {urlsplit(template).hostname} / {day.isoformat()}")

    def _validate(self, frame: pd.DataFrame, day: date) -> None:
        required = {"TradDt", "Sgmt", "Src", "FinInstrmId", "ISIN", "TckrSymb", "SctySrs",
                    "ClsPric", "PrvsClsgPric"}
        if not required <= set(frame.columns) or frame.empty:
            raise ArchiveError("Expected a non-empty cash-market UDiFF file.")
        if not frame["TradDt"].str.strip().eq(day.isoformat()).all():
            raise ArchiveError("The archive trade date differs from the requested session.")
        if not (frame["Src"].str.strip().str.upper().eq(self.market).all()
                and frame["Sgmt"].str.strip().str.upper().eq("CM").all()):
            raise ArchiveError("The archive exchange or segment differs from the request.")

    def load_metadata(self, day: date) -> Archive | None:
        name = f"securities_{day.isoformat()}.csv"
        payload = self._local_file(name, MAX_CSV_BYTES)
        remote = payload is None
        source = f"{self.market} security master / {name}"
        if remote:
            if not self.metadata_url:
                return None
            payload = self._download(day, name, self.metadata_url, MAX_CSV_BYTES)
            source = f"{self.market} security master HTTPS feed / {name}"
        if len(payload) > MAX_CSV_BYTES:
            raise ArchiveError("The security master exceeds the size limit.")
        frame = read_csv(payload)
        if not {"isin", "instrument_id", "company", "instrument_type"} <= set(frame.columns):
            raise ArchiveError("The security master is missing required columns.")
        for column in frame:
            frame[column] = frame[column].str.strip()
        frame["isin"] = frame["isin"].str.upper()
        if frame[["isin", "instrument_id"]].eq("").any().any():
            raise ArchiveError("Security master rows must include an ISIN and instrument ID.")
        if frame.duplicated(["isin", "instrument_id"]).any():
            raise ArchiveError("Security master rows must have unique ISIN and instrument ID pairs.")
        if remote or "date" in frame:
            if "date" not in frame or not frame["date"].eq(day.isoformat()).all():
                raise ArchiveError("The security master date differs from the requested session.")
        return Archive(frame, source)

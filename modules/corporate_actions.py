import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from fractions import Fraction

from models import CorporateAction

ACTION_NAMES = ("Dividend", "Bonus", "Stock Split")
US_CA_SCOPE = "Common-stock actions with a published ex-dividend or split effective date."
ACTION = re.compile(
    r"\b(?:(?P<variant>interim|final|special)\s+)?(?P<dividend>dividends?)\b"
    r"|\b(?P<bonus>bonus)(?:\s+(?:issue|shares?))?\b"
    r"|\b(?P<split>(?:(?:face\s+value|stock|share)\s+)?split(?:s|ting)?\b"
    r"(?:\s*\(\s*sub[\s-]*division\s*\))?|(?:sub[\s-]*division|consolidation)\b)",
    re.IGNORECASE,
)
NUMBER = r"(?:\d[\d,]*(?:\.\d+)?|\.\d+)"
CURRENCY = r"(?:₹|\b(?:rs|re|inr)\.?)\s*[:=-]?\s*"
AMOUNT = re.compile(rf"{CURRENCY}({NUMBER})", re.IGNORECASE)
PER_SHARE = re.compile(rf"({NUMBER})\s+per\s+(?:equity\s+)?share", re.IGNORECASE)
PERCENT = re.compile(rf"({NUMBER})\s*%")
RATIO = re.compile(r"(?<![\w/])([1-9]\d*)\s*[:/]\s*([1-9]\d*)(?![\w/])")
FACE_SPLIT = re.compile(
    rf"\bfrom\s+(?:{CURRENCY})?({NUMBER}).*?\bto\s+(?:{CURRENCY})?({NUMBER})", re.IGNORECASE
)
ACTION_KEYS = ("dividend", "bonus", "split")
CANCELLED = re.compile(r"\b(?:cancell?ed|cancellation|withdrawn)\b", re.IGNORECASE)
UNSET_DATES = {"", "-", "--", "na", "n/a", "null", "tbd", "to be announced", "1900-01-01", "0001-01-01"}


class CorporateActionsError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class ActionPart:
    name: str
    variant: str
    terms: str | None


@dataclass(frozen=True)
class PublishedAction:
    security_id: str
    stock: str
    company: str
    description: str
    ex_date: date | None
    face_value: Decimal | None = None
    action_id: str = ""
    supersedes_id: str = ""
    updated_at: datetime | None = None
    status: str = ""
    disclosure: bool = False
    parts: tuple[ActionPart, ...] = ()


def parse_ex_date(raw: str) -> date | None:
    value = raw.strip()
    if value.lower() in UNSET_DATES:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
    except ValueError:
        pass
    for pattern in ("%d-%b-%Y", "%d %b %Y", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(value, pattern).date()
        except ValueError:
            continue
    raise CorporateActionsError(502, "The exchange returned an unreadable ex-date.")


def positive_number(raw: str) -> Decimal | None:
    value = raw.strip().replace(",", "")
    if not re.fullmatch(NUMBER, value):
        return None
    parsed = Decimal(value)
    return parsed if parsed > 0 else None


def dividend_terms(detail: str, face_value: Decimal | None) -> str | None:
    # A price following "face value" describes the share capital, not the dividend.
    cash_detail = re.split(r"\b(?:on\s+(?:the\s+)?(?:paid.up\s+)?face\s+value|face\s+value)\b",
                           detail, maxsplit=1, flags=re.IGNORECASE)[0]
    amount = AMOUNT.search(cash_detail) or PER_SHARE.search(cash_detail)
    value = positive_number(amount[1]) if amount else None
    if value is None and (percent := PERCENT.search(cash_detail)):
        if face_value is None:
            explicit_face_value = re.search(rf"\bface\s+value(?:\s+of)?\s*{CURRENCY}({NUMBER})",
                                           detail, re.IGNORECASE)
            if explicit_face_value:
                face_value = positive_number(explicit_face_value[1])
        if face_value is not None:
            value = Decimal(percent[1].replace(",", "")) * face_value / 100
    return cash_per_share(value, "Rs. ") if value is not None else None


def cash_per_share(value: Decimal, currency_prefix: str) -> str:
    rendered = format(value, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return f"{currency_prefix}{rendered} per share"


def action_parts(description: str, face_value: Decimal | None = None) -> list[ActionPart]:
    matches = list(ACTION.finditer(description))
    parts = []
    for index, match in enumerate(matches):
        key = next(key for key in ACTION_KEYS if match[key])
        end = matches[index + 1].start() if index + 1 < len(matches) else len(description)
        detail = description[match.end():end]
        terms = None
        if key == "dividend":
            terms = dividend_terms(detail, face_value)
        elif key == "split" and (split := FACE_SPLIT.search(detail)):
            old = positive_number(split[1])
            new = positive_number(split[2])
            if old and new:
                ratio = Fraction(new) / Fraction(old)
                terms = f"{ratio.numerator}:{ratio.denominator}"
        elif ratio := RATIO.search(detail):
            fraction = Fraction(int(ratio[1]), int(ratio[2]))
            terms = f"{fraction.numerator}:{fraction.denominator}"
        parts.append(ActionPart(ACTION_NAMES[ACTION_KEYS.index(key)], (match["variant"] or "").lower(), terms))
    return parts


def is_cancelled(row: PublishedAction) -> bool:
    return bool(row.status.casefold() == "superseded" or CANCELLED.search(row.status)
                or CANCELLED.search(row.description))


def current_versions(rows: list[PublishedAction]) -> list[PublishedAction]:
    superseded = {(row.security_id, row.supersedes_id) for row in rows
                  if row.supersedes_id and row.supersedes_id != row.action_id}
    independent = []
    versions: dict[tuple[str, str], PublishedAction] = {}
    for row in rows:
        if not row.action_id:
            independent.append(row)
            continue
        key = row.security_id, row.action_id
        if key in superseded:
            continue
        current = versions.get(key)
        rank = (row.updated_at or datetime.min, is_cancelled(row))
        if current is None or rank > (current.updated_at or datetime.min, is_cancelled(current)):
            versions[key] = row
    return independent + list(versions.values())


def upcoming_actions(rows: list[PublishedAction], today: date) -> tuple[list[CorporateAction], bool]:
    versions = current_versions(rows)
    events = [(row, part) for row in versions
              for part in (row.parts or action_parts(row.description, row.face_value))]
    cancellations = [(row, part) for row, part in events if is_cancelled(row)]
    candidates = [(row, part) for row, part in events if not is_cancelled(row)]
    dated_by_stock: dict[tuple[str, str], list[tuple[PublishedAction, ActionPart]]] = {}
    for row, part in candidates:
        if row.ex_date is not None:
            dated_by_stock.setdefault((row.security_id, part.name), []).append((row, part))

    def matches(row: PublishedAction, part: ActionPart, other: PublishedAction, terms: ActionPart) -> bool:
        return (
            row.security_id == other.security_id and part.name == terms.name
            and (not part.variant or not terms.variant or part.variant == terms.variant)
            and (not part.terms or not terms.terms or part.terms == terms.terms)
        )

    selected = {}
    ambiguous = False
    for row, part in candidates:
        if row.ex_date is not None and row.ex_date < today:
            continue
        for cancellation, terms in cancellations:
            if (not cancellation.action_id and cancellation.ex_date == row.ex_date
                    and matches(row, part, cancellation, terms)):
                related = {(candidate.action_id, item.variant, item.terms) for candidate, item in candidates
                           if candidate.ex_date == row.ex_date and matches(candidate, item, cancellation, terms)}
                if len(related) == 1:
                    break
                ambiguous = True
        else:
            if row.disclosure and row.ex_date is None and row.updated_at is not None:
                # An announcement and its later calendar entry describe the same action.
                if any(other.ex_date >= row.updated_at.date() and matches(row, part, other, terms)
                       for other, terms in dated_by_stock.get((row.security_id, part.name), [])):
                    continue
            official_id = row.action_id if not row.disclosure else ""
            key = (row.security_id, part.name, part.variant, row.ex_date, part.terms, official_id)
            unknown = "Amount unconfirmed" if part.name == "Dividend" else "Ratio unconfirmed"
            selected.setdefault(key, CorporateAction(
                stock=row.stock, company_name=row.company, CA=f"{part.name} - {part.terms or unknown}",
                date=row.ex_date,
            ))
    actions = sorted(selected.values(), key=lambda item: (item.date is None, item.date or date.max,
                                                          item.stock, item.CA))
    return actions, ambiguous

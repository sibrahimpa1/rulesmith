"""Value transforms, type coercion and value-shape classification."""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any
from urllib.parse import urljoin

from dateutil import parser as dateparser

from rulesmith.rules.models import (
    AbsoluteUrl,
    Default,
    FieldType,
    Lowercase,
    ParseBool,
    ParseDate,
    ParseInt,
    ParseNumber,
    Prefix,
    Regex,
    Replace,
    Strip,
    Transform,
)

_NUM_RE = re.compile(
    r"((?<![0-9A-Za-z.,)%])-(?:[A-Z]{0,3}[$€£¥]\s?)?)?"  # a minus belongs to the number, a dash after a word does not
    r"(\d{1,3}(?:[ \u00a0\u202f\u2009'’]\d{3})+(?!\d)(?:[.,]\d+)?|\d[\d.,]*\d|\d|(?<![0-9A-Za-z.,])\.\d+)"
)
_CREDIT = re.compile(r"^(?:\(\s*(?:[$€£¥]\s*[\d., ]+|[\d., ]+[$€£¥])\s*\)|[$€£¥]\s*\([\d., ]+\))$")
_ISO_DATE = re.compile(r"(?<!\d)\d{4}-\d{1,2}-\d{1,2}(?!\d)")
_SHORT_DATE = re.compile(r"(?<!\d)(\d{1,2})([./-])(\d{1,2})\2\d{2,4}(?!\d)")
_WS = re.compile(r"\s+")
EMAIL_RE = re.compile(r"^[\w.+-]+@[\w-]+(\.[\w-]+)+$")
CURRENCY_RE = re.compile(r"^[\s$€£¥]*-?[\d.,\s ]+\s*(?:[$€£¥]|EUR|USD|GBP|KM|BAM)?$")
DATE_HINT = re.compile(
    r"(\d{4}-\d{2}-\d{2})|(\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\b)|(\d{1,2}[./]\d{1,2}[./]\d{2,4})",
    re.I,
)


class TransformError(ValueError):
    pass


def normalize_ws(value: str) -> str:
    return _WS.sub(" ", value.replace(" ", " ")).strip()


def parse_number(text: str, decimal: str = "auto", whole: bool = False) -> float:
    """The first number in a text. `whole` reads "1.299" as thousands, for counts."""
    text = text.replace("−", "-")
    m = _NUM_RE.search(text)
    if not m:
        raise TransformError(f"no number in {text!r}")
    raw = re.sub(r"[\s'’]", "", m.group(2))
    if decimal == "auto":
        last_dot, last_comma = raw.rfind("."), raw.rfind(",")
        if last_dot >= 0 and last_comma >= 0:
            decimal = "." if last_dot > last_comma else ","
        elif last_comma >= 0:
            # "1,284" / "12,345,678" are thousands; "3,5" / "48,50" / "0,125" are decimals
            tail = raw[last_comma + 1 :]
            decimal = "." if raw.count(",") > 1 or (len(tail) == 3 and raw[0] != "0") else ","
        else:
            decimal = "."
            if raw.count(".") > 1 or (whole and re.fullmatch(r"[1-9]\d{0,2}\.\d{3}", raw)):  # "1.234.567"
                decimal = ","
    raw = raw.replace(",", "") if decimal == "." else raw.replace(".", "").replace(",", ".")
    try:
        value = float(raw)
    except ValueError as exc:
        raise TransformError(f"bad number {text!r}") from exc
    return -value if value and (m.group(1) or _CREDIT.match(normalize_ws(text))) else value


def parse_date(text: str, dayfirst: bool = False) -> str:
    """A missing year is this year and a missing day is the first. Without a month it is not a date: "3 days
    ago" must not turn into the third of whatever month it is."""
    if _ISO_DATE.search(text):
        dayfirst = False
    year = date.today().year
    try:
        found, other = (
            dateparser.parse(text, dayfirst=dayfirst, fuzzy=True, default=datetime(year, m, 1))
            for m in (1, 3)
        )
    except (ValueError, OverflowError) as exc:
        raise TransformError(f"bad date {text!r}") from exc
    if found.month != other.month:
        raise TransformError(f"bad date {text!r}")
    return found.date().isoformat()


def apply_transforms(value: Any, transforms: list[Transform], base_url: str | None = None) -> Any:
    for t in transforms:
        if value is None and not isinstance(t, Default):
            return None
        match t:
            case Strip():
                value = normalize_ws(str(value))
            case Regex(pattern=p, group=g):
                m = re.search(p, str(value))
                value = (m.group(g) if m.groups() else m.group(0)) if m else None
            case Replace(old=o, new=n):
                value = str(value).replace(o, n)
            case ParseNumber(decimal=d):
                value = parse_number(str(value), d)
            case ParseInt():
                value = round(parse_number(str(value), whole=True))
            case ParseBool(true_values=tv, match=mode):
                v = normalize_ws(str(value)).casefold()
                tvs = [x.casefold() for x in tv]
                value = any(x in v for x in tvs) if mode == "contains" else v in tvs
            case ParseDate(dayfirst=df):
                value = parse_date(str(value), df)
            case AbsoluteUrl():
                value = urljoin(base_url or "", str(value))
            case Prefix(prefix=p):
                s = str(value).strip()
                value = s[len(p) :].strip() if s.lower().startswith(p.lower()) else s
            case Lowercase():
                value = str(value).lower()
            case Default(value=dv):
                value = dv if value in (None, "") else value
    return value


def coerce(value: Any, ftype: FieldType) -> Any:
    """Final type coercion after transforms. Raises TransformError when impossible."""
    if value is None:
        return None
    if ftype == "string":
        return normalize_ws(str(value))
    if ftype == "integer":
        if isinstance(value, bool):
            raise TransformError("bool is not an integer")
        if isinstance(value, int):
            return value
        f = value if isinstance(value, float) else parse_number(str(value))
        if abs(f - round(f)) > 1e-9:
            raise TransformError(f"{value!r} is not an integer")
        return round(f)
    if ftype == "number":
        if isinstance(value, bool):
            raise TransformError("bool is not a number")
        return float(value) if isinstance(value, int | float) else parse_number(str(value))
    if ftype == "boolean":
        if isinstance(value, bool):
            return value
        s = str(value).strip().casefold()
        if s in {"true", "yes", "1"}:
            return True
        if s in {"false", "no", "0"}:
            return False
        raise TransformError(f"{value!r} is not a boolean")
    if ftype == "date":
        s = str(value)
        return s if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s) else parse_date(s)
    if ftype == "url":
        s = str(value).strip()
        if not s or " " in s:
            raise TransformError(f"{value!r} is not a url")
        return s
    if ftype == "email":
        s = normalize_ws(str(value))
        if s.lower().startswith("mailto:"):
            s = s[7:]
        if not EMAIL_RE.match(s):
            raise TransformError(f"{value!r} is not an email")
        return s
    return value


def classify_value(value: str) -> str:
    """Rough shape of a raw string: email, url, percent, currency, integer, decimal, date, text, empty."""
    v = normalize_ws(value)
    if not v:
        return "empty"
    if EMAIL_RE.match(v.removeprefix("mailto:")):
        return "email"
    if re.match(r"^(https?://|/|\.\.?/|[\w-]+\.html)", v) or "?id=" in v:
        return "url"
    if re.fullmatch(r"-?[\d.,]+\s*%", v):
        return "percent"
    if re.fullmatch(r"-?[$€£¥]\s*-?[\d.,]+|-?[\d.,]+\s*(?:[$€£¥]|EUR|USD|GBP|KM)", v):
        return "currency"
    if re.fullmatch(r"[-+]?\d{1,3}(,\d{3})+|[-+]?\d+", v):
        return "integer"
    if re.fullmatch(r"[-+]?\d+[.,]\d+", v):
        return "decimal"
    if DATE_HINT.search(v) and len(v) <= 24:
        try:
            parse_date(v)
            return "date"
        except TransformError:
            pass
    if _NUM_RE.search(v) and len(v) <= 40 and re.search(r"\d", v):
        return "text_with_number"
    return "text"


SHAPE_FAMILY = {
    "text_with_number": "text",
    "integer": "number",
    "decimal": "number",
    "currency": "number",
    "percent": "number",
}


def shape_family(shape: str | None) -> str:
    return SHAPE_FAMILY.get(shape or "", shape or "")


def suggest_type_and_transforms(values: list[str]) -> tuple[FieldType, list[Transform]]:
    """Infer a field type and transform chain from sample raw values."""
    shapes = [classify_value(v) for v in values if normalize_ws(v)]
    if not shapes:
        return "string", [Strip()]
    top = max(set(shapes), key=shapes.count)
    if top == "email":
        return "email", [Strip(), Prefix(prefix="mailto:")]
    if top == "url":
        return "url", [Strip(), AbsoluteUrl()]
    if top in {"currency", "percent", "decimal"}:
        return "number", [ParseNumber()]
    if top == "integer":
        return "integer", [ParseInt()]
    if top == "date":
        return "date", [ParseDate()]
    distinct = {normalize_ws(v).casefold() for v in values if normalize_ws(v)}
    if len(distinct) == 2 and all(len(d) < 24 for d in distinct):
        positives = [d for d in distinct if d in ParseBool().true_values]
        if positives:
            return "boolean", [ParseBool(true_values=positives)]
    return "string", [Strip()]


def _comma_decimals(values: list[str]) -> bool:
    """ "1.299 €" alone could be either. Next to "48,50 €" it is a thousand and something."""
    comma = any(re.search(r"\d,\d{1,2}(?![\d.,])", v) for v in values)
    dot = any(re.search(r"\d\.\d{1,2}(?![\d.,])", v) for v in values)
    return comma and not dot and any("," not in v and re.search(r"\d\.\d{3}(?!\d)", v) for v in values)


def _day_first(values: list[str]) -> bool:
    """One 13/02/2026 settles how the whole column is written. Dots mean day first unless a value says otherwise."""
    if any(re.match(r"^\d{1,2}\s+[A-Za-z]", normalize_ws(v)) for v in values):
        return True
    found = [m for v in values if (m := _SHORT_DATE.search(v))]
    if any(int(m[1]) > 12 for m in found):
        return True
    return any(m[2] == "." for m in found) and not any(int(m[3]) > 12 for m in found)


def transforms_for_type(ftype: FieldType, values: list[str]) -> list[Transform]:
    """Transform chain that turns these raw values into `ftype`."""
    shapes = [classify_value(v) for v in values if normalize_ws(v)]
    if ftype == "number":
        return [ParseNumber(decimal="," if _comma_decimals(values) else "auto")]
    if ftype == "integer":
        return [ParseInt()]
    if ftype == "date":
        return [ParseDate(dayfirst=_day_first(values))]
    if ftype == "url":
        return [Strip(), AbsoluteUrl()]
    if ftype == "email":
        return [Strip(), Prefix(prefix="mailto:")]
    if ftype == "boolean":
        distinct = sorted({normalize_ws(v).casefold() for v in values if normalize_ws(v)})
        positives = [d for d in distinct if d in ParseBool().true_values]
        if not positives and len(distinct) == 2:
            positives = distinct[:1]  # polarity unknown; validation (labels or profile) decides
        return [ParseBool(true_values=positives)] if positives else [ParseBool()]
    if "text_with_number" in shapes:
        return [Strip()]
    return [Strip()]


def type_compat(ftype: FieldType, values: list[str]) -> float:
    """0..1: how well raw sample values fit a target field type."""
    vals = [v for v in values if normalize_ws(v)]
    if not vals:
        return 0.0
    ok: float = 0
    for v in vals:
        shape = classify_value(v)
        if ftype == "string":
            ok += 1 if shape in {"text", "text_with_number", "email", "date"} else 0.4
        elif ftype in {"number", "integer"}:
            if shape in {"currency", "percent", "decimal", "integer"}:
                ok += 1 if not (ftype == "integer" and shape in {"currency", "decimal"}) else 0.6
            elif shape == "text_with_number":
                ok += 0.7
        elif ftype == "date":
            ok += 1 if shape == "date" else 0
        elif ftype == "url":
            ok += 1 if shape == "url" else 0
        elif ftype == "email":
            ok += 1 if shape == "email" else 0
        elif ftype == "boolean":
            ok += 0.5
    score = ok / len(vals)
    if ftype == "boolean":
        distinct = {normalize_ws(v).casefold() for v in vals}
        score = 0.9 if len(distinct) <= 2 and len(vals) > 1 and all(len(d) < 24 for d in distinct) else 0.1
    return score

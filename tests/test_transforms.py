import pytest

from rulesmith.rules.models import ParseBool, ParseDate, ParseNumber, Prefix, Regex
from rulesmith.rules.transforms import (
    TransformError,
    apply_transforms,
    classify_value,
    coerce,
    parse_number,
    suggest_type_and_transforms,
    transforms_for_type,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("$1,299.00", 1299.0),
        ("€48.500,00", 48500.0),
        ("3.2%", 3.2),
        ("1,284", 1284.0),
        ("Rated 4.5 out of 5", 4.5),
        ("(1006)", 1006.0),
        ("0.71 kg", 0.71),
        ("−12,5", -12.5),
        ("1.234.567", 1234567.0),
    ],
)
def test_parse_number(text, expected):
    assert parse_number(text) == pytest.approx(expected)


def test_parse_number_without_digits():
    with pytest.raises(TransformError):
        parse_number("n/a")


def test_transform_chain():
    assert apply_transforms("SKU: NW-1001", [Prefix(prefix="SKU:")]) == "NW-1001"
    assert apply_transforms("Order #10250", [Regex(pattern=r"#(\d+)")]) == "10250"
    assert apply_transforms("14 Mar 2026", [ParseDate(dayfirst=True)]) == "2026-03-14"
    assert apply_transforms("Nov 3, 2026", [ParseDate()]) == "2026-11-03"
    assert apply_transforms("In stock", [ParseBool(true_values=["in stock"])]) is True
    assert apply_transforms("Sold out", [ParseBool()]) is False
    assert apply_transforms("€23.750,00", [ParseNumber()]) == 23750.0


def test_coerce_types():
    assert coerce("2 years", "integer") == 2
    assert coerce("mailto:a@b.example", "email") == "a@b.example"
    with pytest.raises(TransformError):
        coerce("not a mail", "email")
    with pytest.raises(TransformError):
        coerce(2.5, "integer")


def test_classify_and_suggest():
    assert classify_value("$19.99") == "currency"
    assert classify_value("3.2%") == "percent"
    assert classify_value("amelia@fjord.example") == "email"
    assert classify_value("product.html?id=3") == "url"
    assert classify_value("Nov 3, 2026") == "date"
    ftype, chain = suggest_type_and_transforms(["In stock", "Out of stock", "In stock"])
    assert ftype == "boolean" and chain[0].true_values == ["in stock"]


def test_boolean_inference_does_not_treat_ids_as_booleans():
    chain = transforms_for_type("boolean", ["NW-1001", "NW-1002", "NW-1003"])
    assert chain[0].true_values == ParseBool().true_values

from __future__ import annotations

# Standard Library
import re
from collections import Counter
from collections.abc import Iterable
from decimal import Decimal

CONTRACT_EXPORT_LABELS = [
    "Contract Type",
    "Description",
    "Availability",
    "Location",
    "Expiration",
    "Sales Tax",
    "Broker's Fee",
    "Deposit",
    "I will pay",
    "I will receive",
    "Items For Sale",
    "Items Required",
]

MULTILINE_LABELS = {"Items For Sale", "Items Required"}


def collapse_whitespace(value: str | None) -> str:
    return " ".join(str(value or "").split()).strip()


def normalize_text(value: str | None) -> str:
    return collapse_whitespace(value).casefold()


def parse_contract_export(raw_text: str) -> dict[str, str]:
    """Parse an in-game contract copy/paste export into labeled fields."""

    fields: dict[str, str] = {}
    current_label: str | None = None

    for raw_line in (raw_text or "").replace("\r", "").split("\n"):
        line = raw_line.strip()
        if not line:
            continue

        if "\t" in raw_line:
            parts = [part.strip() for part in raw_line.split("\t")]
            label = parts[0]
            if label in CONTRACT_EXPORT_LABELS:
                value = " ".join(part for part in parts[1:] if part).strip()
                fields[label] = collapse_whitespace(value)
                current_label = label
                continue

        matched_label = next(
            (label for label in CONTRACT_EXPORT_LABELS if line.startswith(label)),
            None,
        )
        if matched_label is not None:
            value = line[len(matched_label) :].strip("\t :")
            fields[matched_label] = collapse_whitespace(value)
            current_label = matched_label
            continue

        if current_label in MULTILINE_LABELS:
            previous = fields.get(current_label, "")
            fields[current_label] = collapse_whitespace(f"{previous} {line}")

    return fields


def _integer_digits(value: str) -> str | None:
    """Accept ungrouped digits or consistent three-digit groups."""
    if re.fullmatch(r"[0-9]{1,20}", value):
        return value
    if re.fullmatch(r"[1-9][0-9]{0,2}([., ])[0-9]{3}(?:\1[0-9]{3}){0,5}", value):
        return re.sub(r"[., ]", "", value)
    return None


def parse_isk_amount(raw_value: str | None) -> Decimal | None:
    """Read an ISK amount without treating cents as thousands or dropping signs."""

    value = collapse_whitespace(raw_value)
    if not value:
        return None

    match = re.fullmatch(r"([0-9][0-9., ]*?)(?:\s*ISK(?:\s*\([^()]*\))?)?", value, re.I)
    if not match:
        return None
    number = match[1]
    cents = re.search(r"([.,])([0-9]{1,2})$", number)
    if cents:
        number = number[: cents.start()]
        if cents[1] in number:
            return None
    digits = _integer_digits(number)
    if digits is None:
        return None
    return Decimal(f"{digits}.{cents[2]}" if cents else digits)


def parse_contract_items(raw_value: str | None) -> tuple[Counter[str], dict[str, str]]:
    """Parse pasted `Items For Sale` content into normalized item counters."""

    remaining = collapse_whitespace(raw_value)
    items: Counter[str] = Counter()
    labels: dict[str, str] = {}

    while remaining:
        # A following name such as "100MN Afterburner" isn't a thousands group.
        match = re.search(r"\s+x\s+([0-9]+(?:[., ][0-9]{3})*)(?=[ ,;]|$)", remaining)
        if not match:
            # Never validate just the well-formed prefix of a pasted item list.
            return Counter(), {}

        name = collapse_whitespace(remaining[: match.start()])
        digits = _integer_digits(match[1])
        if not name or not digits or int(digits) == 0:
            return Counter(), {}
        quantity = int(digits)

        key = normalize_text(name)
        items[key] += quantity
        labels.setdefault(key, name)
        remaining = remaining[match.end() :].lstrip(" ,;")

    return items, labels


def summarize_counter(
    counter: Counter[str], labels: dict[str, str] | None = None
) -> list[str]:
    labels = labels or {}
    summary: list[str] = []
    for key in sorted(counter.keys()):
        display = labels.get(key) or key
        summary.append(f"{display} x {counter[key]}")
    return summary


def build_expected_items(
    items: Iterable[object],
) -> tuple[Counter[str], dict[str, str]]:
    counter: Counter[str] = Counter()
    labels: dict[str, str] = {}

    for item in items:
        name = collapse_whitespace(getattr(item, "type_name", ""))
        if not name:
            continue
        key = normalize_text(name)
        counter[key] += int(getattr(item, "quantity", 0) or 0)
        labels.setdefault(key, name)

    return counter, labels

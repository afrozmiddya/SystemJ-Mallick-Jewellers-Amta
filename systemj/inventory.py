"""Review starter catalog loader, language detector, normalizer, and validator.

Supports BOTH schemas seamlessly:
  1. Single-text format: {"id": 1, "text": "..."}   (e.g. user-supplied reviews (1).json)
  2. Bilingual paired format: {"id": "visit-0-0", "en": "...", "bn": "..."}
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from pathlib import Path
from typing import Any

_WHITESPACE_RE = re.compile(r"\s+")
_PUNCT_MAP = str.maketrans({
    "\u2019": "'",
    "\u2018": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u2013": "-",
    "\u2014": "-",
})
_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")

FORBIDDEN_EN_PATTERNS: tuple[str, ...] = (
    r"\bbought\b",
    r"\bpurchas\w*\b",
    r"\bshopped\s+for\b",
    r"\bprice\w*\b",
    r"\bcost\w*\b",
    r"\bdiscount\w*\b",
    r"\bcheap\w*\b",
    r"\bexpensive\w*\b",
    r"\baffordable\b",
    r"\bpure\b",
    r"\bpurity\b",
    r"\bhallmark\w*\b",
    r"\bkarat\b",
    r"\b22k\b",
    r"\b24k\b",
    r"\b18k\b",
    r"\bbis\b",
    r"\bmaking\s+charge\w*\b",
    r"\bstaff\b",
    r"\bemployee\w*\b",
    r"\bsalesperson\b",
    r"\bservice\b",
    r"\bpolite\w*\b",
    r"\brude\w*\b",
    r"\bfriendly\b",
    r"\bhelpful\b",
    r"\bhappy\b",
    r"\bgreat\b",
    r"\bamazing\b",
    r"\bexcellent\b",
    r"\bbest\b",
    r"\bworse\b",
    r"\bworst\b",
    r"\bdisappoint\w*\b",
    r"\brecommend\w*\b",
    r"\b5[\s-]*star\w*\b",
    r"\bguarantee\w*\b",
    r"\bwarranty\w*\b",
    r"\btoday\b",
    r"\byesterday\b",
)

FORBIDDEN_BN_SUBSTRINGS: tuple[str, ...] = (
    "কিনেছি",
    "ক্রয়",
    "দাম",
    "মূল্য",
    "ছাড়",
    "ডিসকাউন্ট",
    "সস্তা",
    "খাঁটি",
    "হলমার্ক",
    "ক্যারেট",
    "মেকিং চার্জ",
    "কর্মী",
    "স্টাফ",
    "পরিষেবা",
    "সার্ভিস",
    "ভালো লেগেছে",
    "খুব ভালো",
    "দারুণ",
    "অসাধারণ",
    "হতাশ",
    "খারাপ",
    "সেরা",
    "সুপারিশ",
    "গ্যারান্টি",
    "ওয়ারেন্টি",
    "আজ ",
    "গতকাল",
)

_COMPILED_EN = tuple(re.compile(p, re.IGNORECASE) for p in FORBIDDEN_EN_PATTERNS)


def detect_language(text: str) -> str:
    """Detect whether a single-text entry is Bengali script ('bn') or Latin/English ('en')."""
    bn_chars = sum(1 for ch in text if "\u0980" <= ch <= "\u09ff")
    return "bn" if bn_chars > 15 else "en"


def normalize_text(text: str) -> str:
    """Normalize Unicode, quotes/dashes, whitespace, and case for deduplication."""
    out = unicodedata.normalize("NFC", text).translate(_PUNCT_MAP)
    return _WHITESPACE_RE.sub(" ", out).strip().casefold()


def hash_text(text: str) -> str:
    """SHA-256 hash of normalized text. Returns '' for empty strings."""
    cleaned = (text or "").strip()
    if not cleaned:
        return ""
    return hashlib.sha256(normalize_text(cleaned).encode("utf-8")).hexdigest()


def validate_starter_entry(
    entry: dict[str, Any],
    *,
    enforce_neutral: bool = True,
) -> dict[str, str]:
    """Validate either a single-text {id, text} or paired {id, en, bn} starter entry."""
    if not isinstance(entry, dict):
        raise ValueError("Starter entry must be an object.")
    raw_id = entry.get("id", "")
    eid = str(raw_id).strip()
    if not _ID_RE.match(eid):
        raise ValueError("ID must be 1–64 chars (letters, digits, '.', '_', '-').")

    has_single = "text" in entry and not (entry.get("en") or entry.get("bn"))
    if has_single:
        text = str(entry.get("text", "")).strip()
        if len(text) < 8 or len(text) > 1000:
            raise ValueError("Text must be between 8 and 1000 characters.")
        lang = detect_language(text)
        if enforce_neutral:
            if lang == "en":
                for pat in _COMPILED_EN:
                    if pat.search(text):
                        raise ValueError(
                            f"Text contains an unverified claim or sentiment term ({pat.pattern})."
                        )
            else:
                for bad in FORBIDDEN_BN_SUBSTRINGS:
                    if bad in text:
                        raise ValueError(
                            f"Text contains an unverified claim or sentiment term ('{bad}')."
                        )
        return {
            "id": eid,
            "en": text if lang == "en" else "",
            "bn": text if lang == "bn" else "",
            "text": text,
            "lang": lang,
        }

    en = str(entry.get("en", "")).strip()
    bn = str(entry.get("bn", "")).strip()
    if len(en) < 8 or len(en) > 1000:
        raise ValueError("English text must be between 8 and 1000 characters.")
    if len(bn) < 8 or len(bn) > 1000:
        raise ValueError("Bengali text must be between 8 and 1000 characters.")

    if enforce_neutral:
        for pat in _COMPILED_EN:
            if pat.search(en):
                raise ValueError(
                    f"English text contains an unverified claim or sentiment term ({pat.pattern})."
                )
        for bad in FORBIDDEN_BN_SUBSTRINGS:
            if bad in bn:
                raise ValueError(
                    f"Bengali text contains an unverified claim or sentiment term ('{bad}')."
                )

    return {"id": eid, "en": en, "bn": bn, "text": "", "lang": "both"}


def validate_pool(
    entries: list[dict[str, Any]],
    *,
    min_entries: int = 1,
    enforce_neutral: bool = True,
) -> list[dict[str, str]]:
    """Validate an entire list of unique starter entries (single-text or paired)."""
    if not isinstance(entries, list):
        raise ValueError("reviews.json must be a JSON array.")
    if len(entries) < min_entries:
        raise ValueError(f"Expected at least {min_entries} starter entries, found {len(entries)}.")

    cleaned: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    seen_en: set[str] = set()
    seen_bn: set[str] = set()

    for idx, raw in enumerate(entries):
        item = validate_starter_entry(raw, enforce_neutral=enforce_neutral)
        eid = item["id"]
        if eid in seen_ids:
            raise ValueError(f"Duplicate starter ID at index {idx}: {eid}")

        if item["en"]:
            en_norm = normalize_text(item["en"])
            if en_norm in seen_en:
                raise ValueError(f"Duplicate normalized English text at {eid}: {item['en'][:60]}")
            seen_en.add(en_norm)

        if item["bn"]:
            bn_norm = normalize_text(item["bn"])
            if bn_norm in seen_bn:
                raise ValueError(f"Duplicate normalized Bengali text at {eid}: {item['bn'][:60]}")
            seen_bn.add(bn_norm)

        seen_ids.add(eid)
        cleaned.append(item)

    return cleaned


def load_catalog(path: Path) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Load and validate base entries from reviews.json (verbatim wording preserved)."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    promotions = [item for item in raw if isinstance(item, dict) and item.get("kind") == "promotional"] if isinstance(raw, list) else []
    # Only visit starters are eligible for the Google review flow.
    if isinstance(raw, list):
        raw = [item for item in raw if not isinstance(item, dict) or "kind" not in item]
    return validate_pool(raw, min_entries=0, enforce_neutral=False), promotions


def load_base_pool(path: Path) -> list[dict[str, str]]:
    return load_catalog(path)[0]


def load_brand(path: Path) -> dict[str, Any]:
    """Load brand.json metadata."""
    data = json.loads(path.read_text(encoding="utf-8"))
    for req in ("business", "branch", "review_url", "profile_url"):
        if req not in data:
            raise ValueError(f"brand.json missing required key: {req}")
    return data

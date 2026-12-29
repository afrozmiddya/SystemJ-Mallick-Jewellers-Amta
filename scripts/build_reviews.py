"""Build paired Amta visit starters without suggesting a rating or opinion."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from systemj.inventory import validate_pool  # noqa: E402

LOCATIONS = (
    ("Mallick Jewellers in Amta", "আমতার মল্লিক জুয়েলার্সে", "আমতার মল্লিক জুয়েলার্স"),
    ("the Amta branch of Mallick Jewellers", "মল্লিক জুয়েলার্সের আমতা শাখায়", "মল্লিক জুয়েলার্সের আমতা শাখা"),
    ("Mallick Jewellers in Amta, Howrah", "হাওড়ার আমতায় মল্লিক জুয়েলার্সে", "হাওড়ার আমতার মল্লিক জুয়েলার্স"),
    ("the Mallick Jewellers showroom in Amta", "আমতার মল্লিক জুয়েলার্সের শোরুমে", "আমতার মল্লিক জুয়েলার্সের শোরুম"),
    ("the Mallick Jewellers store in Amta", "আমতায় মল্লিক জুয়েলার্সের দোকানে", "আমতায় মল্লিক জুয়েলার্সের দোকান"),
    ("Mallick Jewellers, Amta", "মল্লিক জুয়েলার্সে (আমতা)", "মল্লিক জুয়েলার্স (আমতা)"),
    ("the Amta showroom of Mallick Jewellers", "মল্লিক জুয়েলার্সের আমতা শোরুমে", "মল্লিক জুয়েলার্সের আমতা শোরুম"),
    ("the Amta store of Mallick Jewellers", "মল্লিক জুয়েলার্সের আমতার দোকানে", "মল্লিক জুয়েলার্সের আমতার দোকান"),
    ("Mallick Jewellers’ branch in Amta, Howrah", "হাওড়ার আমতায় মল্লিক জুয়েলার্সের শাখায়", "হাওড়ার আমতায় মল্লিক জুয়েলার্সের শাখা"),
    ("Mallick Jewellers’ showroom in Amta, Howrah", "হাওড়ার আমতায় মল্লিক জুয়েলার্সের শোরুমে", "হাওড়ার আমতায় মল্লিক জুয়েলার্সের শোরুম"),
    ("Mallick Jewellers’ shop in Amta, Howrah", "হাওড়ার আমতায় মল্লিক জুয়েলার্সের দোকানে", "হাওড়ার আমতায় মল্লিক জুয়েলার্সের দোকান"),
    ("Mallick Jewellers (Amta branch)", "মল্লিক জুয়েলার্সে (আমতা শাখা)", "মল্লিক জুয়েলার্স (আমতা শাখা)"),
)

FRAMES: tuple[tuple[str, str, str], ...] = (
    ("visit", "I visited {en}.", "আমি {bn_loc} গিয়েছিলাম।"),
    ("recent", "I recently visited {en}.", "সম্প্রতি আমি {bn_loc} গিয়েছিলাম।"),
    ("once", "I made a visit to {en}.", "আমি একবার {bn_loc} গিয়েছিলাম।"),
    ("paid", "I paid a visit to {en}.", "আমি {bn_loc} ঘুরে এসেছি।"),
    ("called", "I dropped by {en} for a visit.", "আমি {bn_loc} পরিদর্শন করেছি।"),
    ("stepped", "I stepped into {en}.", "আমি {bn_loc} ঢুকেছিলাম।"),
    ("wentby", "I went by {en}.", "{bn_loc} আমার একবার যাওয়া হয়েছিল।"),
    ("wasat", "I was at {en}.", "আমি {bn_loc} উপস্থিত ছিলাম।"),
    ("brief", "Sharing a brief note from my visit to {en}.", "{bn_loc} যাওয়ার পর এই সংক্ষিপ্ত লেখাটি দিচ্ছি।"),
    ("note", "Here is a short note about my visit to {en}.", "{bn_loc} যাওয়ার বিষয়ে একটি ছোট মতামত দিচ্ছি।"),
    ("feedback", "I am sharing my own feedback on {en}.", "{bn_np} সম্পর্কে আমার নিজের মতামত জানাচ্ছি।"),
    ("update", "Leaving a review after visiting {en}.", "{bn_loc} ভিজিটের পর এই রিভিউটি দিচ্ছি।"),
)


def build_reviews() -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    for loc_idx, (en_loc, bn_loc, bn_np) in enumerate(LOCATIONS):
        for frame_key, en_tpl, bn_tpl in FRAMES:
            entries.append(
                {
                    "id": f"amta-{loc_idx:02d}-{frame_key}",
                    "en": en_tpl.format(en=en_loc),
                    "bn": bn_tpl.format(bn_loc=bn_loc, bn_np=bn_np),
                }
            )
    return validate_pool(entries, min_entries=144, enforce_neutral=True)


def main() -> int:
    pool = build_reviews()
    out_path = ROOT / "reviews.json"
    catalog = list(pool)
    if out_path.exists():
        existing = json.loads(out_path.read_text(encoding="utf-8"))
        catalog.extend(item for item in existing if "kind" in item)
    out_path.write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Wrote {len(pool)} validated unique neutral bilingual starters to {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

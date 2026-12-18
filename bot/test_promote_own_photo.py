# -*- coding: utf-8 -*-
"""Koncept bez vlastnej fotky a koncept len s TecDoc fotkou ostane koncept.

Koncept s vlastnou fotkou prejde bránou zverejnenia. Cena sa pri tom nemení.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from media_licensing import (  # noqa: E402
    HOLD_NO_OWN_PHOTO,
    HOLD_TECDOC_PHOTO,
    filter_usable_supplier_images,
    gallery_without_tecdoc,
    own_photo_hold_reason,
)
from promote_drafts import evaluate, publish_checks  # noqa: E402
from publish_ready_drafts import qa_reasons  # noqa: E402

TECDOC = "https://digital-assets.tecalliance.services/images/qp-123.jpg"
TECDOC_WEB = "https://webservice.tecalliance.services/pegasus-3-0/documents/9"
OWN = "https://www.smartgaraz.sk/wp-content/uploads/2026/12/ziarovka-h7.jpg"
SUPPLIER_OWN = "https://cdnkvikshop.com/q-parts.sk/foto/h7.jpg"


def _product(images, **extra):
    meta = [
        {"key": "_supplier_source", "value": "qparts"},
        {"key": "_cost_price", "value": "6.00"},
        {"key": "_sg_avail", "value": "eu"},
    ]
    meta.extend(extra.pop("meta", []))
    product = {
        "id": extra.pop("id", 1),
        "name": "Žiarovka H7 Osram 12V",
        "sku": extra.pop("sku", "QP-OSRAM-H7"),
        "status": "draft",
        "price": "9.90",
        "regular_price": "9.90",
        "sale_price": "",
        "categories": [
            {"id": 1, "name": "Náhradné diely"},
            {"id": 2, "name": "Svetlá & žiarovky"},
            {"id": 3, "name": "H7"},
        ],
        "stock_status": "instock",
        "description": "Halogénová žiarovka H7, 12 V, 55 W, pre diaľkové a stretávacie svetlá.",
        "short_description": "Žiarovka H7 12V 55W.",
        "images": images,
        "meta_data": meta,
    }
    product.update(extra)
    return product


def _meta(product):
    return {m.get("key"): m.get("value") for m in product.get("meta_data") or [] if isinstance(m, dict)}


class OwnPhotoGateTest(unittest.TestCase):
    def test_no_photo_stays_draft(self):
        product = _product([])
        reasons, _name = evaluate(product)
        self.assertIn(HOLD_NO_OWN_PHOTO, reasons)
        self.assertIn(HOLD_NO_OWN_PHOTO, qa_reasons(product, 500))

    def test_tecdoc_only_stays_draft(self):
        for src in (TECDOC, TECDOC_WEB, "https://cdn.tecdoc.net/img/1.jpg"):
            product = _product([{"id": 7, "src": src}])
            reasons, _name = evaluate(product)
            self.assertIn(HOLD_TECDOC_PHOTO, reasons, src)
            self.assertNotIn(HOLD_NO_OWN_PHOTO, reasons, src)
            self.assertIn(HOLD_TECDOC_PHOTO, qa_reasons(product, 500), src)

    def test_rehosted_tecdoc_is_not_own(self):
        product = _product(
            [{"id": 8, "src": OWN}],
            meta=[{"key": "_sg_image_original_url", "value": TECDOC}, {"key": "_sg_image_source", "value": "tecdoc"}],
        )
        self.assertEqual(own_photo_hold_reason(product), HOLD_TECDOC_PHOTO)
        reasons, _name = evaluate(product)
        self.assertIn(HOLD_TECDOC_PHOTO, reasons)

    def test_own_photo_is_ready_and_price_unchanged(self):
        product = _product([{"id": 9, "src": OWN}], id=103, sku="QP-OSRAM-H7-OWN")
        reasons, _name = evaluate(product)
        self.assertNotIn(HOLD_NO_OWN_PHOTO, reasons)
        self.assertNotIn(HOLD_TECDOC_PHOTO, reasons)
        self.assertEqual(reasons, [], reasons)
        meta = _meta(product)
        extra, fix = publish_checks(product, meta, "qparts")
        self.assertEqual(extra, [])
        self.assertNotIn("regular_price", fix)
        self.assertNotIn("sale_price", fix)
        self.assertEqual(product["regular_price"], "9.90")
        qa = [r for r in qa_reasons(product, 500) if r in (HOLD_NO_OWN_PHOTO, HOLD_TECDOC_PHOTO)]
        self.assertEqual(qa, [])

    def test_supplier_cdn_photo_counts_as_own(self):
        product = _product([{"id": 10, "src": SUPPLIER_OWN}])
        self.assertIsNone(own_photo_hold_reason(product))

    def test_mixed_gallery_drops_tecdoc_keeps_own(self):
        product = _product([
            {"id": 1, "src": TECDOC},
            {"id": 2, "src": SUPPLIER_OWN},
        ])
        self.assertIsNone(own_photo_hold_reason(product))
        self.assertEqual(gallery_without_tecdoc(product), [{"id": 2}])

    def test_tecdoc_url_is_not_imported(self):
        kept = filter_usable_supplier_images([TECDOC, SUPPLIER_OWN], supplier_source="qparts")
        self.assertEqual(kept, [SUPPLIER_OWN])

    def test_existing_rules_still_hold_with_photo(self):
        product = _product([{"id": 9, "src": OWN}])
        product["regular_price"] = ""
        product["price"] = ""
        reasons, _name = evaluate(product)
        self.assertIn("no_price", reasons)
        self.assertNotIn(HOLD_NO_OWN_PHOTO, reasons)

    def test_from_file_only_own_photo_is_ready(self):
        rows = [
            _product([], id=101, sku="QP-NO-PHOTO"),
            _product([{"id": 7, "src": TECDOC}], id=102, sku="QP-TECDOC"),
            _product([{"id": 9, "src": OWN}], id=103, sku="QP-OWN"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "drafts.jsonl"
            out = Path(tmp) / "out.json"
            src.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(ROOT / "promote_drafts.py"), "--from-file", str(src), "--out", str(out)],
                cwd=str(ROOT.parent),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr[-2000:] + proc.stdout[-2000:])
            data = json.loads(out.read_text(encoding="utf-8"))
        ready_ids = {row["id"] for row in data["ready"]}
        self.assertEqual(ready_ids, {103})
        held = data["summary"]["held_reasons"]
        self.assertGreaterEqual(held.get(HOLD_NO_OWN_PHOTO, 0), 1)
        self.assertGreaterEqual(held.get(HOLD_TECDOC_PHOTO, 0), 1)
        self.assertEqual(data["summary"]["published"], 0)
        self.assertTrue(data["summary"]["dry_run"])


if __name__ == "__main__":
    unittest.main()

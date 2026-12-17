#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Q-Parts (q-parts.sk, AMSA s. r. o., Bratislava) — verejný katalóg, bez prihlásenia.

Berieme LEN vlastné dáta Q-Parts zo zoznamov kategórií (schema.org ItemList na stránke kategórie):
názov, značka, číslo výrobku, EAN, cena s DPH, sklad, kategória Q-Parts, fotka (len ak nie je z TecDoc CDN).
NEBERIEME (rozhodnutie majiteľa 17.12.2026, licencia TecDoc/TecAlliance):
  - sekciu „Autodiely / Katalóg autodielov“ a ďalšie katalógy dielov podľa vozidla (TecDoc platforma),
  - použitie vo vozidlách, OE čísla, technické kritériá, texty a fotky z TecDoc (tecalliance.services),
  - repasované / výmenné diely (vratná záloha) — nejdú do obchodu ani do Heureka feedu.
Náklad = verejná cena Q-Parts s DPH (B2B dohoda zatiaľ nie je), predaj = pricing.calculate_retail (HQ marža).
Tempo: robots.txt Crawl-delay 10 s → min. 10 s medzi požiadavkami, žiadne ?query URL (robots Disallow /*?).
Kurzor (poradie kategórií) v bot/data/qparts_cursor.json → ďalší beh pokračuje.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Dict, Iterator, List, Optional

from .base import BaseSupplier, ProductRaw

BASE = "https://q-parts.sk"
CAT_SITEMAP = BASE + "/api/sitemap/sitemap/category"
CURSOR = Path(__file__).resolve().parent.parent / "data" / "qparts_cursor.json"
UA = "Mozilla/5.0 (compatible; SmartGarazBot/1.0; +https://www.smartgaraz.sk) Chrome/131.0"

# Vlastný (nie TecDoc) sortiment Q-Parts — 1. úroveň URL kategórie. Poradie = priorita.
ALLOWED_TOP = (
    "autochemia-kvapaliny", "autochemia-a-kvapaliny", "oleje-maziva", "oleje-a-maziva",
    "oleje-a-mazivapodla-vyrobcu", "oleje-a-mazivapodla-pouzitia", "oleje-a-maziva-podla-vyrobcu",
    "oleje-a-maziva-podla-pouzitia", "brzdove-kvapaliny", "autobaterie", "ziarovky",
    "autoprislusenstvo", "naradievybavenie-dielne", "dielna-naradie", "dielna-a-naradie", "naradie",
    "servisne-vybavenie-a-naradie", "servis-auta", "servis-klimatizacie", "ochranne-pracovne-pomocky",
    "univerzalne-diely", "univerzalne-a-opravne-diely",
)
# Katalógové stromy z TecDoc platformy (cesta kategórie v ItemList) → vždy preskočiť.
TECDOC_PATH = re.compile(r"^(autodiely|katal[óo]g autodielov|origin[áa]lne diely|oem)\b", re.I)
TECDOC_MEDIA = re.compile(r"tecalliance|tecdoc|tecalliance\.services", re.I)
REPAS = re.compile(r"\brepas|\bv[ýy]menn[ýy]|\bvratn[áa] z[áa]loha|\bexchange\b|\bgeneral(n[ée])? oprav", re.I)


def _norm_sku(s: str) -> str:
    return re.sub(r"[^A-Z0-9.\-]+", "", (s or "").upper().replace(" ", ""))


class QpartsSupplier(BaseSupplier):
    name = "qparts"
    _public_only = True

    def __init__(self, http=None, credentials=None):
        super().__init__(http=http, credentials=credentials or {})
        self.http.delay = max(float(getattr(self.http, "delay", 0) or 0), float(os.getenv("QPARTS_DELAY", "10")))
        try:
            self.http.session.headers.update({"User-Agent": UA, "Accept-Language": "sk-SK,sk;q=0.9"})
        except Exception:
            pass
        self.stats: Dict[str, int] = {"leaves": 0, "items": 0, "tecdoc_skip": 0, "repas_skip": 0, "no_price": 0,
                                      "tecdoc_img_dropped": 0, "dup_skip": 0}

    # ------------------------------------------------------------ cursor
    @staticmethod
    def _load_cursor() -> Dict:
        try:
            return json.loads(CURSOR.read_text())
        except Exception:
            return {"i": 0, "rounds": 0}

    @staticmethod
    def _save_cursor(c: Dict) -> None:
        try:
            CURSOR.parent.mkdir(parents=True, exist_ok=True)
            CURSOR.write_text(json.dumps(c))
        except Exception:
            pass

    # ------------------------------------------------------------ discovery
    def leaf_categories(self) -> List[str]:
        r = self.http.get(CAT_SITEMAP)
        if r.status_code != 200:
            print(f"[qparts] category sitemap HTTP {r.status_code}", flush=True)
            return []
        urls = [u.strip() for u in re.findall(r"<loc>([^<]+)</loc>", r.text or "") if "?" not in u]
        paths = sorted({u.replace(BASE, "").rstrip("/") for u in urls if u.startswith(BASE + "/")})
        pset = set(paths)
        # list = kategória bez podkategórií (podkategória = dlhšia cesta s rovnakým prefixom)
        leaves = [p for i, p in enumerate(paths) if not (i + 1 < len(paths) and paths[i + 1].startswith(p + "/"))]
        order = {t: n for n, t in enumerate(ALLOWED_TOP)}
        keep = [p for p in leaves if p.split("/")[1:2] and p.split("/")[1] in order]
        keep.sort(key=lambda p: (order[p.split("/")[1]], p))
        print(f"[qparts] kategórie: {len(pset)} spolu, listov {len(leaves)}, vlastný sortiment {len(keep)}", flush=True)
        return keep

    def discover_product_urls(self, limit: Optional[int] = None) -> List[str]:
        return [BASE + p for p in self.leaf_categories()[: limit or None]]

    # ------------------------------------------------------------ parse
    def parse_listing(self, path: str) -> List[ProductRaw]:
        url = BASE + path
        r = self.http.get(url)
        if r.status_code != 200:
            print(f"[qparts] {r.status_code} na kategórii", flush=True)
            return []
        out: List[ProductRaw] = []
        for m in re.finditer(r'<script[^>]*application/ld\+json[^>]*>(.*?)<\/script>', r.text or "", re.S):
            try:
                d = json.loads(m.group(1))
            except Exception:
                continue
            if not isinstance(d, dict) or d.get("@type") != "ItemList":
                continue
            for el in d.get("itemListElement") or []:
                p = self._from_item((el or {}).get("item") or {}, path)
                if p:
                    out.append(p)
        return out

    def _from_item(self, it: Dict, path: str) -> Optional[ProductRaw]:
        self.stats["items"] += 1
        name = re.sub(r"\s+", " ", str(it.get("name") or "")).strip()
        cats = it.get("category") or []
        cats = cats if isinstance(cats, list) else [cats]
        cat = next((str(c) for c in cats if isinstance(c, str) and c.strip()), "")
        if TECDOC_PATH.search(cat):
            self.stats["tecdoc_skip"] += 1
            return None
        if REPAS.search(name) or REPAS.search(cat):
            self.stats["repas_skip"] += 1
            return None
        art = str(it.get("sku") or it.get("mpn") or "").strip()
        offers = it.get("offers") or []
        off = offers[0] if isinstance(offers, list) and offers else (offers if isinstance(offers, dict) else {})
        try:
            price = float(off.get("price"))
        except Exception:
            price = 0.0
        if not name or not art or price <= 0:
            self.stats["no_price"] += 1
            return None
        brand = it.get("brand") or {}
        brand = str(brand.get("name") if isinstance(brand, dict) else brand or "").strip()
        ean = str(it.get("gtin13") or it.get("gtin") or "").strip()
        ean = ean if re.fullmatch(r"\d{8,14}", ean) else ""
        imgs = [str(u) for u in (it.get("image") or []) if isinstance(u, str)]
        if any(TECDOC_MEDIA.search(u) for u in imgs):
            self.stats["tecdoc_img_dropped"] += 1
        imgs = [u for u in imgs if not TECDOC_MEDIA.search(u) and "cdnkvikshop.com/q-parts.sk/" in u][:1]
        avail = str(off.get("availability") or "")
        instock = avail.endswith("InStock")
        purl = str(off.get("url") or it.get("@id") or "").split("#", 1)[0]
        sku = "QP-" + _norm_sku((brand[:12] + "-" if brand else "") + art)
        return ProductRaw(
            name=name, source="qparts", supplier_url=purl, sku=sku[:100], ean=ean, brand=brand,
            cost_price=f"{price:.2f}", stock_status="instock" if instock else "onbackorder",
            delivery_text="1–2 pracovné dni" if instock else "na objednávku",
            existing_images=imgs,
            raw_extra={"_sg_supplier": "qparts", "_sg_supplier_art_no": art, "catalog_url": BASE + path,
                       "price_basis": "Q-Parts verejná cena s DPH (bez B2B dohody)", "unit_cost": price,
                       "stock_text": avail.rsplit("/", 1)[-1], "qparts_category": cat,
                       "media_source": "q-parts.sk", "media_allowed": "pending"},
        )

    # ------------------------------------------------------------ catalog
    def iter_catalog(self, limit: Optional[int] = None) -> Iterator[ProductRaw]:
        leaves = self.leaf_categories()
        if not leaves:
            return
        c = self._load_cursor()
        i = int(c.get("i") or 0)
        if i >= len(leaves):
            i = 0
            c["rounds"] = int(c.get("rounds") or 0) + 1
        n = 0
        max_leaves = int(os.getenv("SG_QP_MAX_LEAVES", "0") or 0)
        done_leaves = 0
        seen: set = set()  # ten isty produkt je v Q-Parts vo viacerych kategoriach -> len raz za beh
        while i < len(leaves):
            items = []
            for p in self.parse_listing(leaves[i]):
                if p.sku in seen:
                    self.stats["dup_skip"] += 1
                    continue
                seen.add(p.sku)
                items.append(p)
            self.stats["leaves"] += 1
            done_leaves += 1
            remaining = (limit - n) if limit else None
            if remaining is not None and len(items) > remaining:
                # nedokončený list → kurzor ostane na ňom (skip-existing preskočí už importované)
                for p in items[:remaining]:
                    yield p
                n += remaining
                break
            for p in items:
                yield p
            n += len(items)
            i += 1
            c["i"] = i
            c["total_leaves"] = len(leaves)
            self._save_cursor(c)
            if (limit and n >= limit) or (max_leaves and done_leaves >= max_leaves):
                break
        print("[qparts] " + json.dumps({**self.stats, "cursor": c.get("i"), "of": len(leaves)}), flush=True)

    def parse_product(self, url: str) -> Optional[ProductRaw]:
        return None

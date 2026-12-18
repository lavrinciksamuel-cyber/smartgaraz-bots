#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Zverejni koncepty, ktoré spĺňajú pravidlá kvality; ostatné ostávajú koncept.

Pravidlá (všetky musia platiť):
  * konkrétna kategória (nie „Auto chémia“ dump / Nezaradené / len „Náhradné diely“ / [orphan])
    a sedí s typom dielu (taxonomy.match_keyword_category, ak typ vieme určiť);
  * hlavný autodiel má OE číslo (oe_publish_rule; drobné komponenty, chémia, náradie výnimka);
  * cena > 0 a nie pod nákupnou cenou (ceny sa NEMENIA);
  * slovenský názov — CZ názvy sa najprv preložia existujúcou logikou (sk_part_names);
    ak po preklade ostanú české slová, produkt ostáva koncept;
  * stav skladu nastavený (Skladom v SR / Sklad v EÚ / Nedostupné = stock_status);
  * Würth len s overeným balením + pôvodom (rovnaké pravidlo ako publish_ready_drafts);
  * TSS sa zverejňuje priamo pri splnení pravidiel; ručné zadržanie (_sg_manual_hold) sa rešpektuje;
  * vlastná fotka produktu. Placeholder ani fotka z TecDocu / TecAlliance
    (tecalliance.services a podobné) sa nepočíta — produkt ostane koncept
    s dôvodom v _sg_hold_reason. Pri zverejnení sa TecDoc súbory z galérie zhodia.

  python bot/promote_drafts.py --dry-run
  python bot/promote_drafts.py --batch 100
  python bot/promote_drafts.py --from-file drafts.jsonl --dry-run   # offline vyhodnotenie
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

LOG = logging.getLogger("promote_drafts")

FIELDS = "id,name,sku,status,price,regular_price,sale_price,categories,stock_status,manage_stock,stock_quantity,images,meta_data"
# Dump / fallback kategórie — produkt v nich = bez kategórie.
GENERIC_CATS = {"auto chémia", "nezaradené", "uncategorized", "náhradné diely", "ostatné", "iné"}
VALID_STOCK = {"instock", "outofstock", "onbackorder"}
# České znaky / slová, ktoré v slovenčine nie sú (po preklade sk_part_names).
CZ_CHARS = re.compile(r"[řůěŘŮĚ]")
CZ_WORDS = re.compile(
    r"\b(filtr|sada\s+filtr(?!ov)\w*|kotouč\w*|tlumič\w*|čidlo|snímač\s+otáček|světl\w*|převod\w*|"
    r"vzduchový\s+filtr|olejový\s+filtr|palivový\s+filtr|brzdové\s+destičky|destičk\w*|"
    r"těsnění|ložisko\s+kola|zapalovací|svíčk\w*|žhavicí|chladič\s+motoru|motoru|"
    r"vodní|spojka\s+kompletní|lambda\s+sonda\s+zadní|řemen\w*|klínov\w*|"
    r"částic|sazov\w*|kola\b|přední|zadní|levý|levé|horní|dolní)\b",
    re.I,
)
BULK_RE = re.compile(r"\b(20|25|55|58|60|200|205|208|1000)\s*l\b", re.I)  # sudy / IBC — nepublikovať
OIL_VISC = re.compile(r"^(\d+W-\d+|Ostatné viskozity|Motorové oleje)$")
JUNK = re.compile(
    r"^(szekop\s+)?(filtre|1\.9\s*tdi|octavia\s+ii)\b|placeholder|lorem|test product|untitled|"
    r"originální\s+díl\s+\w+\s+náhradný\s+diel|originálny\s+náhradný\s+diel",
    re.I,
)


def _meta(p: dict) -> dict:
    return {m.get("key"): m.get("value") for m in (p.get("meta_data") or []) if isinstance(m, dict)}


def _f(v):
    try:
        return float(str(v).replace(",", "."))
    except (TypeError, ValueError):
        return None


def sk_name(name: str) -> str:
    """Existujúci CZ→SK preklad názvov (rovnaký ako pri importe)."""
    try:
        from ai_engine import normalize_sk_product_name

        return normalize_sk_product_name(name)
    except Exception:
        try:
            from sk_part_names import normalize_part_name

            return normalize_part_name(name)
        except Exception:
            return name


def is_czech(name: str) -> bool:
    return bool(CZ_CHARS.search(name or "") or CZ_WORDS.search(name or ""))


def evaluate(p: dict) -> tuple[list[str], str | None]:
    """→ (dôvody prečo nie, nový_názov_ak_treba_preložiť)."""
    meta = _meta(p)
    name = (p.get("name") or "").strip()
    sku = (p.get("sku") or "").strip()
    src = str(meta.get("_supplier_source") or meta.get("_sg_supplier") or "").lower()
    reasons: list[str] = []

    if str(meta.get("_sg_manual_hold") or "").strip() not in ("", "0"):
        return ["manual_hold"], None
    # TSS publishes directly, with the same rules as the other suppliers.

    # cena
    price = _f(p.get("regular_price")) or _f(p.get("price")) or 0.0
    cost = _f(meta.get("_cost_price"))
    if price <= 0:
        reasons.append("no_price")
    elif cost and cost > 0 and price + 0.009 < cost:
        reasons.append("below_cost")
    elif cost and cost > 0 and price > 0:
        from pricing import bad_cost_reason
        if bad_cost_reason(cost, price, supplier=src, name=name, sku=sku) == "cost_outlier":
            reasons.append("cost_outlier")
    # Pro-Tec: parser/ceny sa opravujú — zverejni len so známou nákupnou cenou a cenou nad ňou.
    if src == "pro-tec" and price > 0 and not (cost and cost > 0 and price > cost + 0.009):
        reasons.append("protec_price_not_above_cost")

    # kategória
    cats = [(c.get("name") or "").replace("&amp;", "&").strip() for c in (p.get("categories") or [])]
    specific = [c for c in cats if c.lower() not in GENERIC_CATS and not c.lower().startswith("[orphan]")]
    if not specific:
        reasons.append("no_category")
    else:
        try:
            from taxonomy import match_keyword_category

            raw = {"name": name, "sku": sku, "brand": "", "description": ""}
            expected = None if src in ("ideo", "tss") else match_keyword_category(raw)  # TSS/ideo: kategória z mapy dodávateľa
            ok = not expected or any(
                (node in cats) or any(node in c or c in node for c in cats) for node in expected
            )
            # Oleje: iná viskozita/„Ostatné viskozity“ v rámci Motorových olejov = OK.
            if not ok and expected[0].startswith("Motorové oleje") and any(OIL_VISC.match(c) for c in cats):
                ok = True
            # Batérie: taxonómia ich hádže k štartérom, „Autobatérie“ je správne.
            if not ok and "Autobatérie" in cats and re.search(r"batéri|akumul", name, re.I):
                ok = True
            if not ok:
                reasons.append("wrong_category")
        except Exception:
            pass

    # OE číslo pre hlavné diely
    try:
        from oe_publish_rule import has_oe_numbers, needs_oe

        if src not in ("tss", "ideo") and needs_oe(name, meta) and not has_oe_numbers(meta, sku):  # príslušenstvo bez OE
            reasons.append("no_oe")
    except Exception:
        pass

    # názov
    new_name = None
    if BULK_RE.search(name):
        reasons.append("bulk_pack")
    if len(name) < 6 or JUNK.search(name):
        reasons.append("bad_name")
    elif is_czech(name):
        fixed = sk_name(name)
        if not fixed or is_czech(fixed):
            try:  # slovník fráz + slov z klasifikátora (bez AI)
                from draft_classifier import to_sk

                fixed = to_sk(fixed or name)
            except Exception:
                pass
        if fixed and fixed != name and not is_czech(fixed):
            new_name = fixed
        else:
            reasons.append("czech_name")

    # sklad
    if str(p.get("stock_status") or "").lower() not in VALID_STOCK:
        reasons.append("no_stock_status")

    # Würth balenie / pôvod (cena je za balenie)
    if src == "wurth" and not (str(meta.get("_sg_pack_verified") or "") == "1" and meta.get("_sg_origin")):
        reasons.append("wurth_pack_unverified")

    if not sku:
        reasons.append("no_sku")

    # Vlastná fotka je podmienka. TecDoc / TecAlliance sa ako fotka nepočíta.
    try:
        from media_licensing import own_photo_hold_reason

        photo = own_photo_hold_reason(p, meta)
        if photo:
            reasons.append(photo)
    except Exception:
        reasons.append("chýba vlastná fotka")
    return reasons, new_name


def publish_checks(p: dict, meta: dict, src: str) -> tuple[list[str], dict]:
    """Publish checks: a purchase price is present and plausible,
    predaj ≥ nákup s DPH × 1,20 (Würth: najprv DPH; TSS/ideo: nákup s DPH + 30 %),
    sklad/dostupnosť (Skladom v SR / Sklad v EÚ / Nedostupné) konzistentné.
    Vráti (dôvody na držanie, opravy do payloadu). Opravy = cena na floor, dostupnosť."""
    from pricing import calculate_retail_ideo, cost_with_vat_for, min_profit_price

    reasons: list[str] = []
    fix: dict = {}
    name = p.get("name") or ""
    cost = _f(meta.get("_cost_price")) or _f(meta.get("_sg_unit_cost")) or 0.0
    price = _f(p.get("regular_price")) or _f(p.get("price")) or 0.0
    if cost <= 0:
        reasons.append("no_cost")
    elif price > 0:
        cwv = cost_with_vat_for(cost, supplier=src, name=name)
        floor = calculate_retail_ideo(cwv).retail_price if src in ("tss", "ideo") else min_profit_price(cwv)
        if floor > 0 and price + 0.009 < floor:
            if floor > price * 1.6:
                reasons.append("price_far_below_cost")  # podozrivé dáta – nech pozrie človek
            else:
                fix["regular_price"] = f"{floor:.2f}"
        sale = _f(p.get("sale_price")) or 0.0
        if floor > 0 and sale > 0 and sale + 0.009 < floor:
            fix["sale_price"] = ""
    try:
        from availability import classify_existing, meta_rows, stock_payload

        av = classify_existing(p, meta)
    except Exception:
        av = None
    if not av or av.get("avail") not in ("sr", "eu", "na", "unknown"):
        reasons.append("no_availability")
    else:
        want_oos = av["avail"] == "na"
        is_oos = (p.get("stock_status") or "") == "outofstock"
        norm = lambda x: "eu" if x == "unknown" else x  # noqa: E731  (web: neznámy pôvod = Sklad v EÚ)
        if norm(meta.get("_sg_avail")) != norm(av["avail"]) or want_oos != is_oos:
            pay: dict = {"meta_data": meta_rows(av)}
            stock_payload(pay, "eu" if av["avail"] == "unknown" else av["avail"], current=p)
            if av["avail"] == "unknown":
                pay["meta_data"] = [m for m in pay["meta_data"] if m["key"] != "_sg_avail_oos"] + [{"key": "_sg_avail_oos", "value": ""}]
            fix.update(pay)
    return reasons, fix


def _wc():
    url = (os.environ.get("WC_URL") or "").rstrip("/")
    ck = os.environ.get("WC_CONSUMER_KEY") or ""
    cs = os.environ.get("WC_CONSUMER_SECRET") or ""
    if not (url and ck and cs):
        raise SystemExit("Chýba WC_URL / WC_CONSUMER_KEY / WC_CONSUMER_SECRET")
    return url, (ck, cs)


def iter_drafts(url, auth, session, sleep: float, state: dict):
    """Koncepty po 100 cez offset (id asc). Zverejnené počas behu z listu draftov
    vypadnú, preto offset = načítané − zverejnené (state["published"]) — nič sa nepreskočí."""
    from shop_guard import wait_if_slow

    fetched = 0
    while True:
        wait_if_slow()
        offset = max(0, fetched - int(state.get("published", 0)))
        t = time.monotonic()
        r = None
        for attempt in range(4):
            try:
                r = session.get(
                    f"{url}/wp-json/wc/v3/products",
                    auth=auth,
                    params={"status": "draft", "per_page": 100, "offset": offset, "orderby": "id", "order": "asc", "_fields": FIELDS},
                    timeout=120,
                )
                if r.ok:
                    break
            except Exception as exc:
                LOG.warning("GET offset %d: %s", offset, exc)
            time.sleep(30 * (attempt + 1))
        if r is None or not r.ok:
            LOG.error("Offset %d sa nenačítal — koniec listovania", offset)
            return
        batch = r.json() or []
        dt = time.monotonic() - t
        fetched += len(batch)
        for p in batch:
            yield p
        if len(batch) < 100:
            return
        time.sleep(sleep if dt < 8 else (10 if dt < 15 else 30))


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)-7s | %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--batch", type=int, default=100)
    ap.add_argument("--max", type=int, default=0, help="max zverejnených za beh (0 = bez limitu)")
    ap.add_argument("--sleep", type=float, default=1.0)
    ap.add_argument("--from-file", default="", help="JSONL konceptov (offline, bez zápisu)")
    ap.add_argument("--out", default="", help="zapíš JSON so zoznamom ready id + dôvodmi")
    ap.add_argument("--no-checks", action="store_true", help="vypni kontroly ceny/nákupu/dostupnosti (neodporúča sa)")
    ap.add_argument("--tag-held", action="store_true", help="zapíš dôvod držania do meta _sg_hold_reason")
    a = ap.parse_args()

    import requests
    import shop_guard  # noqa: F401  (zvýši http.client._MAXHEADERS)

    session = requests.Session()
    state = {"published": 0}
    if a.from_file:
        a.dry_run = True
        src_iter = (json.loads(l) for l in open(a.from_file, encoding="utf-8") if l.strip())
        url = auth = None
    else:
        url, auth = _wc()
        src_iter = iter_drafts(url, auth, session, a.sleep, state)

    from shop_guard import wait_if_slow

    seen = set()
    reasons = Counter()
    primary = Counter()
    by_src = Counter()
    ready: list[dict] = []
    held: dict = {}
    published = failed = renamed = 0

    def flush(chunk):
        nonlocal published, failed
        if not chunk or a.dry_run:
            return
        wait_if_slow()
        t = time.monotonic()
        try:
            r = session.post(f"{url}/wp-json/wc/v3/products/batch", auth=auth, json={"update": chunk}, timeout=180)
            upd = (r.json() or {}).get("update") or [] if r.ok else []
        except Exception as exc:
            LOG.warning("batch výnimka: %s", exc)
            upd = []
        ok = sum(1 for u in upd if (u or {}).get("status") == "publish")
        published += ok
        state["published"] = published
        failed += len(chunk) - ok
        dt = time.monotonic() - t
        LOG.info("batch %d → publish %d (%.1fs), spolu %d", len(chunk), ok, dt, published)
        time.sleep(30 if dt > 8 else a.sleep)

    fixes_by = Counter()
    by_sup = Counter()
    tag_chunk: list[dict] = []
    tagged = 0

    def tag_flush():
        nonlocal tagged
        if not tag_chunk:
            return
        wait_if_slow()
        try:
            r = session.post(f"{url}/wp-json/wc/v3/products/batch", auth=auth, json={"update": list(tag_chunk)}, timeout=180)
            if r.ok:
                tagged += len(tag_chunk)
        except Exception as exc:
            LOG.warning("tag batch: %s", exc)
        tag_chunk.clear()

    pending: list[dict] = []
    total = 0
    from progress_report import Progress
    prog = Progress("promote")
    for p in src_iter:
        pid = int(p.get("id") or 0)
        if pid in seen or (p.get("status") or "draft") != "draft":
            continue
        seen.add(pid)
        total += 1
        prog.set(done=total, ok=published, changed=published, errors=failed)
        if total % 2000 == 0:
            LOG.info("prejdených %d konceptov, zatiaľ ready %d", total, len(pending))
        rs, new_name = evaluate(p)
        meta = _meta(p)
        src = str(meta.get("_supplier_source") or meta.get("_sg_supplier") or "?").lower()
        fix: dict = {}
        if not a.no_checks:
            rs2, fix = publish_checks(p, meta, src)
            rs = rs + [r_ for r_ in rs2 if r_ not in rs]
            if fix:
                fixes_by[("price_fixed" if "regular_price" in fix else "") or "avail_fixed"] += 1
        by_sup[(src, rs[0] if rs else "ready")] += 1
        if rs and a.tag_held and not a.dry_run and meta.get("_sg_hold_reason") != ",".join(rs):
            tag_chunk.append({"id": pid, "meta_data": [{"key": "_sg_hold_reason", "value": ",".join(rs)}]})
            if len(tag_chunk) >= 100:
                tag_flush()
        if rs:
            for r_ in rs:
                reasons[r_] += 1
            key = rs[0]
            primary[key] += 1
            held.setdefault(key, [])
            if len(held[key]) < 15:
                held[key].append(f"#{pid} {(p.get('name') or '')[:70]}")
            continue
        by_src[src] += 1
        upd = {"id": pid, "status": "publish", **fix}
        try:
            from media_licensing import gallery_without_tecdoc

            kept = gallery_without_tecdoc(p, meta)
            if kept is not None:
                upd["images"] = kept
        except Exception:
            LOG.warning("TecDoc galéria #%s sa nepodarila oddeliť", pid)
        if meta.get("_sg_hold_reason"):
            upd.setdefault("meta_data", []).append({"key": "_sg_hold_reason", "value": ""})
        if new_name:
            upd["name"] = new_name
            renamed += 1
        ready.append({"id": pid, "name": new_name or p.get("name"), "src": src})
        pending.append(upd)
        # Zverejňuj priebežne (offset v iter_drafts zohľadní zverejnené) — prerušený beh nestratí prácu.
        if len(pending) >= a.batch:
            flush(pending)
            pending = []
        if a.max and len(ready) >= a.max:
            break
    flush(pending)
    tag_flush()
    prog.set(done=total, ok=published, changed=published, errors=failed, final=True)
    LOG.info("prejdených %d konceptov, ready %d, zverejnených %d", total, len(ready), published)

    summary = {
        "drafts_scanned": total,
        "ready": len(ready),
        "published": published if not a.dry_run else 0,
        "failed": failed,
        "renamed_cz_to_sk": renamed,
        "ready_by_supplier": dict(by_src),
        "held_reasons": dict(reasons.most_common()),
        "held_primary": dict(primary.most_common()),
        "fixes": dict(fixes_by),
        "held_tagged": tagged,
        "by_supplier": {f"{k[0]}:{k[1]}": v for k, v in sorted(by_sup.items(), key=lambda x: -x[1])},
        "held_examples": held,
        "dry_run": a.dry_run,
    }
    if a.out:
        Path(a.out).write_text(json.dumps({"summary": summary, "ready": ready}, ensure_ascii=False, indent=1), encoding="utf-8")
    print("SG_RESULT " + json.dumps({k: v for k, v in summary.items() if k != "held_examples"}, ensure_ascii=False))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

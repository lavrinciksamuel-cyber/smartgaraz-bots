# -*- coding: utf-8 -*-
"""Kategórie pre Q-Parts (autochémia, kozmetika, dielenská chémia) podľa názvu produktu.

Generické keyword pravidlá zaraďovali značku (Liqui Moly, Motul…) do "Motorové oleje" aj pre
prísady a čističe. Tu sa rozhoduje podľa TYPU produktu v názve. Vracia cestu z CATEGORY_TREE
alebo None (potom produkt ostane koncept s dôvodom "nejasná kategória").
"""
from __future__ import annotations

import re
import unicodedata
from typing import List, Optional


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s or "").lower())
    return "".join(ch for ch in s if not unicodedata.combining(ch))


CHEM = "Autochémia & Aditíva"
KOZ = "Autokozmetika & Detail"
DIEL = "Dielenská chémia & Údržba"

# (regex nad názvom bez diakritiky, cesta) — poradie = priorita.
_RULES = [
    # --- AdBlue / SCR
    (r"adblue|ad blue|ad-blue|mocovin|\bscr\b|noxy|\bdef\b", [CHEM, "AdBlue & SCR"]),
    # --- DPF / FAP
    (r"\bdpf\b|\bfap\b|eolys|filtr\w* (pevnych|sadzi)|pevnych castic|regeneraci\w* filtra|regenerator", [CHEM, "Čističe DPF / EGR"]),
    (r"\begr\b", [CHEM, "Čističe DPF / EGR"]),
    # --- chladenie
    (r"chladi(c|a)|radiator|chladic", [CHEM, "Starostlivosť o chladiaci systém"]),
    # --- úniky
    (r"stop (strat|unik|olejov)|proti uniku|unik\w* oleja|stop leak|tesniac\w* hmot|tesnenie unik", [CHEM, "Tesnenie únikov"]),
    # --- olejový systém / ochrana motora
    (r"prisad\w* do (motorov\w* |prevodov\w* )?olej|oil booster|oil system|olej\w* usadenin|zdvih\w*|hydraulick|motor doc|moto dok|engine doc|oil additive|stabilizaci\w* oleja|keramick\w* prisad|cera tec|prisad\w* (pre|na) motocykl|\b4t\b", [CHEM, "Starostlivosť o olejový systém"]),
    (r"motor protect|ochrana motora|engine protect|ochrana pred opotrebenim|proti opotrebeniu|shooter", [CHEM, "Ochrana motora"]),
    # --- výplachy
    (r"transmission flush|preplach\w* prevod|vyplach\w* prevod|automatick\w* prevodovk|transmission conditioner|cistic\w* \w* ?prevodovk", [CHEM, "Výplachy prevodovky"]),
    (r"preplach|vyplach|engine flush|motor flush|engine clean|engine shampoo|cistenie motora|clean motor|motor clean", [CHEM, "Výplachy motora"]),
    # --- palivový systém
    (r"vstrekovac|vstrekovan|palivov\w* (system|sustav)|skrtiac|vahy vzduchu|saci\w* system|sacieho|diesel system|petrol system|common rail|cistic\w* (benzin|nafto|diesel)|system cleaner|jetclean|usadenin|sadzi", [CHEM, "Čističe palivového systému"]),
    (r"priso?d|prisad|aditiv|additive|oktan|cetan|stabilizator|e10|\blpg\b|\bcng\b|\bcvl\b|ceraprotect|nafty|benzin|palivo|\bphm\b|zimna|speed", [CHEM, "Aditíva do nafty & benzínu"]),
    # --- klimatizácia
    (r"klimatiz|klima ", [CHEM, "Klimatizácia"]),
    # --- dielenská chémia: reťaze, mazivá
    (r"cistic\w* (na )?retaz|retaz\w* cistic|odmastov|cistic\w* brzd", [DIEL, "Čističe bŕzd & Odmasťovače"]),
    (r"retaz|mazac\w* sprej|vazelin|mazivo|\bpasta\b mazac", [DIEL, "Mazivá & Pasty"]),
    (r"odhrdzov|uvolnov|wd-?40", [DIEL, "Odhrdzovače & Uvoľňovače"]),
    (r"tmel|lepid|tesnen", [DIEL, "Tesnenia & Lepidlá"]),
    # --- kozmetika
    (r"stierac", [KOZ, "Exteriér & umývanie"]),
    (r"kartac|aplikator|houba|stetec|utierk|mikrovlakn|handri", [KOZ, "Detailingové náradie"]),
    (r"disk|kolies|kolesa|deironiz|iron|rims|wheel", [KOZ, "Disky & pneumatiky"]),
    (r"pneumatik|pneu\b|dressing|tire|guma|gumu|gumy", [KOZ, "Disky & pneumatiky"]),
    (r"kokpit|interier|cockpit|koz[ae]|cal[uú]n|palubn", [KOZ, "Interiér"]),
    (r"vosk|lestenie|lestic|\bwax\b|polish|brusna pasta|chrom|plastelin|skrabanc|ceramic|keramick\w* (ochran|povlak|sealing)|sealing", [KOZ, "Leštenie & vosky"]),
    (r"sklo|skiel|skla\b|skle|glass|stierac|zahmlieva|hmyz|insekt|umyvan|umyva|sampon|shampoo|plast|blackouter|trim|narazn|cistiac|cistic|laser|kokpit|odstranovac|pena", [KOZ, "Exteriér & umývanie"]),
]
_COMPILED = [(re.compile(p), path) for p, path in _RULES]

# Názov je len kód dielu / bez popisu → žiadna kategória (zostane koncept).
_CODE_ONLY = re.compile(r"^(oem\s+\w+\s+)?(originaln\w*\s+diel\s+)?[0-9a-z\-/. ]{4,}$", re.I)


def qparts_category(name: str, brand: str = "") -> Optional[List[str]]:
    n = _fold(name)
    n = re.sub(r"\s+", " ", n).strip()
    if not n or "originalny diel" in n:
        return None
    for rx, path in _COMPILED:
        if rx.search(n):
            return list(path)
    return None

"""EU-Emissionshandel (Union Registry): Anlagen nach Tätigkeitscode, mit geprüften Emissionen.

Quelle: https://union-registry-data.ec.europa.eu (öffentlich, täglich aktualisiert, ohne Anmeldung).
Erfasst sind alle Anlagen über den Schwellen der EU-ETS-Richtlinie (z. B. Glas > 20 t/Tag).
Länder: EU, Norwegen, Island, Liechtenstein; Grossbritannien bis 2020, Nordirland (XI) seither.
"""

import csv
import gzip
import io
import json
import re
import time
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from . import Candidate

API = "https://union-registry-data.ec.europa.eu/api/data-download"
EVIDENCE = "https://union-registry-data.ec.europa.eu/report/welcome"
CACHE = Path(__file__).resolve().parents[2] / "data" / "cache" / "eu_ets"
MAX_AGE_S = 7 * 24 * 3600

REGISTRY_COUNTRY = {
    "AT": "Österreich", "BE": "Belgien", "BG": "Bulgarien", "CY": "Zypern", "CZ": "Tschechien", "DE": "Deutschland",
    "DK": "Dänemark", "EE": "Estland", "ES": "Spanien", "FI": "Finnland", "FR": "Frankreich", "GR": "Griechenland",
    "HR": "Kroatien", "HU": "Ungarn", "IE": "Irland", "IS": "Island", "IT": "Italien", "LI": "Liechtenstein",
    "LT": "Litauen", "LU": "Luxemburg", "LV": "Lettland", "MT": "Malta", "NL": "Niederlande", "NO": "Norwegen",
    "PL": "Polen", "PT": "Portugal", "RO": "Rumänien", "SE": "Schweden", "SI": "Slowenien", "SK": "Slowakei",
    "GB": "Vereinigtes Königreich", "XI": "Vereinigtes Königreich",
}
# Das Vereinigte Königreich ist seit 2021 im eigenen UK-ETS; hier stehen nur Altdaten bis 2020
# (und Nordirland nur für Strom). Es gilt deshalb als nicht abgedeckt.
COVERED_COUNTRIES = sorted(set(REGISTRY_COUNTRY.values()) - {"Vereinigtes Königreich"})

# Tätigkeitscodes vor 2013 (1–9) gegenüber den heutigen (20–47). Mineralwolle, Gips, Aluminium,
# Chemie usw. kamen erst 2013 dazu und haben keinen alten Code.
OLD_TO_NEW = {"1": {"20"}, "2": {"21"}, "3": {"22"}, "4": {"23"}, "5": {"24", "25"}, "6": {"29", "30"},
              "7": {"31"}, "8": {"32"}, "9": {"35", "36"}}


def _get(url: str, timeout: int = 180) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (data import)"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def _cached(name: str, url: str) -> bytes:
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / name
    if not path.exists() or time.time() - path.stat().st_mtime > MAX_AGE_S:
        path.write_bytes(_get(url))
    return path.read_bytes()


def _downloads() -> dict[str, str]:
    return {e["name"]: e["url"] for e in json.loads(_cached("downloads.json", API))}


def activities() -> dict[str, str]:
    """Alle Tätigkeitscodes mit Bezeichnung (amtliche Liste aus den Registerdaten)."""
    result: dict[str, str] = {}
    for row in _operators():
        result.setdefault(row["ACTIVITY_TYPE_CODE"], row["ACTIVITY_TYPE"])
    return dict(sorted(result.items(), key=lambda kv: int(kv[0] or 0)))


def _operators() -> list[dict]:
    raw = _cached("operators.csv.gz", _downloads()["Operators Daily"])
    return list(csv.DictReader(io.StringIO(gzip.decompress(raw).decode("utf-8", errors="replace"))))


def _xlsx_rows(data: bytes, sheet: str) -> list[dict[int, str]]:
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    z = zipfile.ZipFile(io.BytesIO(data))
    strings = ["".join(t.itertext()) for t in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", ns)]

    def col(ref: str) -> int:
        n = 0
        for ch in re.match(r"[A-Z]+", ref).group():
            n = n * 26 + ord(ch) - 64
        return n - 1

    rows = []
    for row in ET.fromstring(z.read(sheet)).iter(f"{{{ns['m']}}}row"):
        out = {}
        for c in row.findall("m:c", ns):
            v = c.find("m:v", ns)
            if v is not None:
                out[col(c.get("r"))] = strings[int(v.text)] if c.get("t") == "s" else v.text
        rows.append(out)
    return rows


def _emissions() -> dict[tuple[str, str], dict[int, float]]:
    """(Registry, Anlagen-ID) -> {Jahr: t CO2e} aus der neusten Datei der geprüften Emissionen."""
    files = {int(m.group(1)): url for name, url in _downloads().items()
             if (m := re.fullmatch(r"Verified Emissions for (\d{4})", name))}
    latest = max(files)
    rows = _xlsx_rows(_cached(f"verified_{latest}.xlsx", files[latest]), "xl/worksheets/sheet2.xml")
    head_index = next(i for i, r in enumerate(rows) if "REGISTRY_CODE" in r.values())
    name = {v: k for k, v in rows[head_index].items()}
    years = {int(v[-4:]): k for v, k in name.items() if re.fullmatch(r"VERIFIED_EMISSIONS_\d{4}", str(v))}
    result = {}
    for r in rows[head_index + 1:]:
        values = {}
        for year, k in years.items():
            try:
                values[year] = float(r.get(k, ""))
            except ValueError:
                pass
        result[(r.get(name["REGISTRY_CODE"], ""), r.get(name["INSTALLATION_IDENTIFIER"], ""))] = values
    return result


def judge(emissions: dict[int, float]) -> tuple[bool | None, str]:
    """In Betrieb? Massgebend ist das letzte gemeldete Jahr (das neuste Jahr fehlt oft noch)."""
    reported = {y: v for y, v in emissions.items() if v is not None}
    if not reported:
        return False, "nie geprüfte Emissionen gemeldet (seit 2008)"
    last = max(reported)
    if reported[last] <= 0:
        return False, f"{last}: keine Emissionen"
    if last < time.gmtime().tm_year - 3:
        return False, f"letzte Meldung {last}"
    before = [reported[y] for y in (last - 1, last - 2, last - 3) if reported.get(y)]
    if before and reported[last] < 0.3 * (sum(before) / len(before)):
        return True, f"starker Einbruch {last} ({int(reported[last])} t gegenüber Ø {int(sum(before) / len(before))} t), evtl. geschlossen"
    return True, ""


def installations(codes: list[str], countries: list[str] | None = None) -> list[Candidate]:
    """Alle Anlagen mit einem der Tätigkeitscodes (heutige Codes 20–47; alte werden umgerechnet)."""
    wanted = {str(c) for c in codes}
    emissions = _emissions()
    out = []
    for r in _operators():
        code = r["ACTIVITY_TYPE_CODE"]
        if not (code in wanted or OLD_TO_NEW.get(code, set()) & wanted):
            continue
        country = REGISTRY_COUNTRY.get(r["REGISTRY_CODE"])
        if not country or (countries and country not in countries):
            continue
        values = emissions.get((r["REGISTRY_CODE"], r["INSTALLATION_IDENTIFIER"]), {})
        active, warning = judge(values)
        out.append(Candidate(
            source="eu_ets", source_id=f"{r['REGISTRY_CODE']}-{r['INSTALLATION_IDENTIFIER']}",
            name=r["INSTALLATION_NAME"].strip(' "“”'), company=(r["ACCOUNT_HOLDER_NAME"] or r["INSTALLATION_NAME"]).strip(' "“”'),
            country=country, city=r["CITY"] if r["CITY"] != "-" else "",
            address=" ".join(x for x in (r["ADDRESS1"], r["POSTAL_CODE"]) if x and x != "-"),
            activity=r["ACTIVITY_TYPE"], emissions={y: v for y, v in sorted(values.items())[-6:]},
            active=active, warning=warning, evidence_url=EVIDENCE,
        ))
    return out

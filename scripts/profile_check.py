"""Mechanische Prüfung eines Rohstoff-Profils. Keine KI: nur amtliche Listen und echte Abfragen.

Geprüft wird pro Code:
  - Gibt es ihn in der amtlichen Liste? (HS: UN Comtrade, NACE: Eurostat, EU ETS: Union Registry,
    EPA: Subpart-Liste; NAICS über die Probeabfrage)
  - Liefert er etwas? (Probeabfrage: Anlagen in den Registern, Exporte des Ursprungslands)
Und für das ganze Profil:
  - Finden die Register-Filter die bekannten Abnehmer und die Firmen, die schon im CRM stehen?

    python3 scripts/profile_check.py  # Kurztest mit Dolomit/Glas-Codes
"""

import json
import re
import time
import unicodedata
import urllib.request
from pathlib import Path

import search_api
from sources import epa, eu_ets

CACHE = Path(__file__).resolve().parent.parent / "data" / "cache" / "codes"
MAX_AGE_S = 30 * 24 * 3600
HS_URL = "https://comtradeapi.un.org/files/v1/app/reference/HS.json"
REPORTERS_URL = "https://comtradeapi.un.org/files/v1/app/reference/Reporters.json"
NACE_URL = "https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/codelist/ESTAT/NACE_R2?format=JSON"
COMTRADE = "https://comtradeapi.un.org/data/v1/get/C/A/HS"

KINDS = {
    "hs": "Warencode (HS)",
    "nace": "Branchencode (NACE)",
    "eu_ets": "EU-Emissionshandel",
    "epa_subpart": "US-Register (Subpart)",
    "naics": "US-Branchencode (NAICS)",
}


def _get(url: str, headers: dict | None = None, timeout: int = 120) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (data import)", **(headers or {})})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def _cached_json(name: str, url: str):
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / name
    if not path.exists() or time.time() - path.stat().st_mtime > MAX_AGE_S:
        path.write_bytes(_get(url))
    return json.loads(path.read_text(encoding="utf-8-sig"))


# ---------- amtliche Listen ----------

def hs_list() -> dict[str, str]:
    return {r["id"]: r["text"] for r in _cached_json("hs.json", HS_URL)["results"] if r["id"].isdigit()}


def nace_list() -> dict[str, str]:
    labels = _cached_json("nace.json", NACE_URL)["category"]["label"]
    return {k: v for k, v in labels.items() if re.fullmatch(r"[A-U]\d{0,4}", k)}


def normalize(kind: str, code: str) -> str:
    code = str(code).strip().upper()
    if kind == "hs":
        return re.sub(r"\D", "", code)
    if kind == "nace":
        return re.sub(r"[^A-Z0-9]", "", code)          # "23.13" -> "2313", "C23.13" -> "C2313"
    if kind == "epa_subpart":
        return re.sub(r"^SUBPART\s*", "", code)
    return re.sub(r"\D", "", code)


def official_label(kind: str, code: str, lists: dict) -> tuple[str, str]:
    """(normierter Code, amtliche Bezeichnung) oder (Code, '') wenn es ihn nicht gibt."""
    code = normalize(kind, code)
    if kind == "nace":
        table = lists["nace"]
        if code in table:
            return code, table[code]
        match = [k for k in table if k[1:] == code and k[0].isalpha()]
        return (match[0], table[match[0]]) if len(match) == 1 else (code, "")
    table = lists.get(kind)
    if table is None:       # NAICS: keine Liste, die Probeabfrage entscheidet
        return code, ""
    return code, table.get(code, "")


def load_lists() -> dict:
    return {"hs": hs_list(), "nace": nace_list(), "eu_ets": eu_ets.activities(), "epa_subpart": epa.subparts()}


# ---------- Probeabfragen ----------

# Comtrade nutzt teils neuere Ländernamen als Clay bzw. das CRM.
REPORTER_ALIASES = {"turkey": "turkiye", "czech republic": "czechia", "usa": "united states of america",
                    "united states": "united states of america", "russia": "russian federation",
                    "south korea": "rep. of korea", "korea": "rep. of korea", "vietnam": "viet nam",
                    "uk": "united kingdom",
                    "ivory coast": "cote d'ivoire", "moldova": "rep. of moldova", "tanzania": "united rep. of tanzania",
                    "bolivia": "bolivia (plurinational state of)", "laos": "lao people's dem. rep."}


def _plain(text: str) -> str:
    return unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower().strip()


def origin_reporter(origin_english: str) -> int | None:
    wanted = _plain(origin_english)
    wanted = REPORTER_ALIASES.get(wanted, wanted)
    for r in _cached_json("reporters.json", REPORTERS_URL)["results"]:
        names = {_plain(r.get(k, "")) for k in ("text", "reporterDesc", "reporterNote")}
        isos = {_plain(r.get("reporterCodeIsoAlpha2", "")), _plain(r.get("reporterCodeIsoAlpha3", ""))}
        if not r.get("isGroup") and (wanted in names or wanted in isos):
            return int(r["id"])
    return None


def hs_exports(code: str, reporter: int | None) -> tuple[int | None, float | None]:
    """(Jahr, exportierte Tonnen des Ursprungslands) für den neusten verfügbaren Jahrgang."""
    key = search_api.ENV.get("COMTRADE_API_KEY")
    if not key or reporter is None:
        return None, None
    for year in range(time.gmtime().tm_year - 1, time.gmtime().tm_year - 4, -1):
        url = (f"{COMTRADE}?reporterCode={reporter}&period={year}&cmdCode={code}&flowCode=X&partnerCode=0"
               f"&partner2Code=0&customsCode=C00&motCode=0")
        try:
            data = json.loads(_get(url, {"Ocp-Apim-Subscription-Key": key})).get("data") or []
        except OSError:
            return None, None
        if data:
            return year, round(sum((r.get("netWgt") or 0) for r in data) / 1000)
        time.sleep(1)
    return None, 0


# ---------- Namensabgleich ----------

LEGAL = set("""sa s a ag gmbh ead ad jsc ltd limited inc llc spa s p sas sarl srl r l as a s sp z o oo zoo bv b v nv n v
plc co kg ohg oy oyj ab aps sl group holding holdings the company corporation corp gruppe industries industry industrie
industria de der die la le el et and und of eood ooo pjsc ojsc zao sro s r o kft zrt nyrt doo d o o dd""".split())
GENERIC = set("""glass glas glasswork glassworks glasswerk verre verrerie vetro vetreria vidrio vidriera vidro cam steklo staklo
szklo sklo sklarny huta works factory plant fabrik werk international europe european""".split())


def tokens(name: str) -> set[str]:
    text = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    return {t for t in re.findall(r"[a-z0-9]+", text) if t not in LEGAL}


def distinct(name: str) -> set[str]:
    return {t for t in tokens(name) if t not in GENERIC and len(t) >= 2}


def matches(reference: str, candidate_names: list[str]) -> bool:
    ref = distinct(reference)
    if not ref:
        return False
    for name in candidate_names:
        cand_all, cand = tokens(name), distinct(name)
        if ref <= cand_all or (cand and cand <= tokens(reference)):
            return True
    return False


# ---------- Prüfung des Profils ----------

def check(codes: list[dict], references: list[dict], origin_english: str = "") -> dict:
    """codes: [{kind, code, ...}]. Ergänzt jeden Code um label, valid, probe, status.

    references: [{name, country, website, kind}] bekannte Abnehmer und CRM-Firmen.
    """
    lists = load_lists()
    reporter = origin_reporter(origin_english) if origin_english else None
    register_hits: list = []
    for entry in codes:
        kind = entry["kind"]
        code, label = official_label(kind, entry["code"], lists)
        entry["code"], entry["label"] = code, label
        probe, note = None, ""
        try:
            if kind == "eu_ets" and label:
                found = [c for c in eu_ets.installations([code]) if c.active]
                register_hits += found
                top = {}
                for c in found:
                    top[c.country] = top.get(c.country, 0) + 1
                probe = len(found)
                note = ", ".join(f"{k} {v}" for k, v in sorted(top.items(), key=lambda kv: -kv[1])[:5])
            elif kind == "epa_subpart" and label:
                found = epa.facilities(subpart_names=[code])
                register_hits += found
                probe = len(found)
            elif kind == "naics":
                found = epa.facilities(naics=[code])
                register_hits += found
                probe = len(found)
                label = label or ("in Gebrauch im US-Register" if probe else "")
            elif kind == "hs" and label:
                year, tons = hs_exports(code, reporter)
                probe = tons
                note = f"Exporte {origin_english} {year}: {tons} t" if year else "keine Exportdaten des Ursprungslands"
        except (OSError, RuntimeError, ValueError) as err:
            note = f"Probeabfrage fehlgeschlagen: {err}"[:200]
        entry["label"], entry["probe"], entry["probe_note"] = label, probe, note
        if not label:
            entry["status"], entry["check_note"] = "rejected", "Code gibt es in der amtlichen Liste nicht"
        elif kind in ("eu_ets", "epa_subpart", "naics") and not probe:
            entry["status"], entry["check_note"] = "warning", "Code gültig, aber keine Anlagen in Betrieb gefunden"
        else:
            entry["status"], entry["check_note"] = "ok", ""

    covered = set(eu_ets.COVERED_COUNTRIES) | set(epa.COVERED_COUNTRIES)
    by_country: dict[str, list[str]] = {}
    for c in register_hits:
        # Anlage, Betreiber und Ort zusammen: "Verallia - Wirges" steht im Register als
        # Anlage "… Wirges" des Betreibers "Verallia Deutschland AG".
        by_country.setdefault(c.country, []).append(" ".join(filter(None, [c.name, c.company, c.city])))
    recall = {"total": 0, "found": 0, "found_names": [], "missing": [], "not_covered": 0}
    seen = set()
    for ref in references:
        key = (ref["country"], " ".join(sorted(distinct(ref["name"]))))
        if key in seen or not distinct(ref["name"]):
            continue
        seen.add(key)
        if ref["country"] not in covered:
            recall["not_covered"] += 1
            continue
        recall["total"] += 1
        if matches(ref["name"], by_country.get(ref["country"], [])):
            recall["found"] += 1
            recall["found_names"].append(f"{ref['name']} ({ref['country']})")
        else:
            recall["missing"].append({"name": ref["name"], "country": ref["country"], "kind": ref.get("kind", "")})
    recall["covered_countries"] = sorted(covered)
    return {"codes": codes, "recall": recall, "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}


if __name__ == "__main__":
    demo = [{"kind": "hs", "code": "251810"}, {"kind": "nace", "code": "23.13"}, {"kind": "nace", "code": "99.99"},
            {"kind": "eu_ets", "code": "31"}, {"kind": "eu_ets", "code": "33"}, {"kind": "epa_subpart", "code": "N"},
            {"kind": "naics", "code": "327213"}]
    refs = [{"name": "Trakya Glass Bulgaria EAD", "country": "Bulgarien", "website": ""},
            {"name": "Vetropack Austria", "country": "Österreich", "website": ""},
            {"name": "Erfundene Glas AG", "country": "Deutschland", "website": ""},
            {"name": "Şişecam", "country": "Türkei", "website": ""}]
    result = check(demo, refs, "Türkiye")
    for e in result["codes"]:
        print(e["kind"], e["code"], e["status"], "|", e["label"][:50], "|", e["probe"], e["probe_note"][:80])
    print(json.dumps(result["recall"], ensure_ascii=False)[:600])

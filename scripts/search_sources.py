"""Quellen für die Firmensuche eines Landes, vorbereitet ohne Claude.

Vor jedem Land legt run_search.py zwei Listen in SEARCH_WORKDIR/sources/ ab:
  register-<Land>.json     laufende Anlagen aus amtlichen Registern (Codes aus dem bestätigten Rohstoff-Profil)
  antigravity-<Land>.json  Firmen, die Antigravity selbst gefunden hat, mit wörtlichem Zitat; das Skript
                           prüft, ob das Zitat wirklich auf der genannten Seite steht

Claude sieht beide erst nach seiner eigenen Recherche (search_crm.py sources) und kann sie nicht ändern:
Der Ordner sources/ ist für ihn nicht beschreibbar. Beim Eintragen liest search_crm.py den Beleg von hier.

    python3 scripts/search_sources.py --country Bulgarien            # beide Listen bauen und anzeigen
    python3 scripts/search_sources.py --country Bulgarien --no-agy   # nur Register
"""

import hashlib
import html
import json
import time
import os
import re
import sys
import unicodedata
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agy_bridge  # noqa: E402
import profile_check  # noqa: E402
import search_api  # noqa: E402
from sources import epa, eu_ets  # noqa: E402

WORKDIR = Path(os.environ.get("SEARCH_WORKDIR") or Path.home() / ".search-work")
MAX_AGY_ROWS = 60
# Antigravitys Länderliste wird wiederverwendet, solange sie jünger ist als das und das Profil gleich blieb:
# ein Land, das mehrere Läufe braucht, kostet die Suche nur einmal
AGY_CACHE = Path(__file__).resolve().parent.parent / "data" / "sources-cache"
AGY_CACHE_DAYS = 30

AGY_TASK = """Du suchst für einen Rohstofflieferanten ({commodity}) alle Firmen in {country}, die den Rohstoff selbst
verbrauchen. In Frage kommen diese Abnehmerbranchen:
{industries}

Suche gründlich mit Websuche und Browser, auch in der Landessprache, in Verbandslisten, Konzern-Werkslisten und
Nachrichten. Nur Werke in {country}, die den Rohstoff selbst verarbeiten (nicht nur handeln oder weiterverarbeiten):
Werke in Betrieb, UND Werke im Bau oder kurz vor dem Start, wenn es einen konkreten, aktuellen Beleg gibt (Spatenstich,
Baufortschritt, geplanter Start). Werke im Bau sind besonders wichtig. Lieber eine Firma weniger als eine erfundene.

Für jedes Werk brauchst du eine Seite, die du selbst geöffnet hast und die belegt, was dort hergestellt wird, am besten
die offizielle Website. Kopiere daraus einen kurzen Satz WÖRTLICH (zeichengenau, in der Originalsprache, höchstens 200
Zeichen), der die Herstellung belegt. Nicht übersetzen, nicht kürzen, nicht umformulieren.

Im Antwortblock je Werk eine Datenzeile:
{{"name": "<Firma bzw. Werk>", "city": "<Ort>", "website": "<offizielle Website>", "industry": "<Branche aus der Liste>", "evidence_url": "<Seite mit dem Zitat>", "quote": "<wörtliches Zitat>", "operating": "<woran du erkennst, dass das Werk heute läuft, mit Datum; bei Werken im Bau: IM BAU, Stand und geplanter Start, mit Datum>"}}
Gibt es im Land keine solchen Werke, eine einzige Zeile: {{"none": true, "reason": "<was du geprüft hast>"}}"""


def safe_name(country: str) -> str:
    return "".join(ch if ch.isalnum() else "_" for ch in country)


def source_file(kind: str, country: str, workdir: Path = WORKDIR) -> Path:
    return workdir / "sources" / f"{kind}-{safe_name(country)}.json"


def plain(text: str) -> str:
    text = unicodedata.normalize("NFKC", html.unescape(text or "")).lower()
    text = re.sub(r"[\u2018\u2019\u201a\u201b\u2032`´]", "'", text)
    text = re.sub(r"[\u201c\u201d\u201e\u201f\u2033«»]", '"', text)
    text = re.sub(r"[\u2010-\u2015]", "-", text)
    return re.sub(r"\s+", " ", text).strip()


# ---------- Abgleich mit dem CRM ----------

_COUNTRY_TOKENS: set[str] | None = None


def country_tokens() -> set[str]:
    """Wörter aus Ländernamen (Bulgaria, Deutschland, Kingdom …): sagen nichts über die Firma."""
    global _COUNTRY_TOKENS
    if _COUNTRY_TOKENS is None:
        names = list(eu_ets.REGISTRY_COUNTRY.values())
        try:
            names += [r.get("text", "") for r in profile_check._cached_json("reporters.json", profile_check.REPORTERS_URL)["results"]]
        except Exception:
            pass
        # Nur einwortige Ländernamen: "New" aus "New Zealand" kann Teil eines Firmennamens sein ("New Glass")
        _COUNTRY_TOKENS = {t for n in names for t in [profile_check.tokens(n)] if len(t) == 1 for t in t}
    return _COUNTRY_TOKENS


# Füllwörter in Ortsnamen ("San Polo di Piave", "Lohr am Main"): wählen kein Werk aus
PLACE_STOP = set("""del della delle dei degli von vom zum zur sur sul sulla san sankt saint sainte santa santo sant
les los las aan bei unter ober nad pod""".split())


def name_tokens(text: str) -> set[str]:
    """Wörter eines Namens; Abkürzungen aus Einzelbuchstaben zählen als ein Wort ("O-I" = "oi")."""
    words = re.findall(r"[a-z0-9]+", unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower())
    out, run = set(profile_check.tokens(text)), ""
    for w in words + [""]:
        if len(w) == 1:
            run += w
            continue
        if len(run) >= 2:
            out.add(run)
        run = ""
    return out


def mark_in_crm(rows: list[dict], texts: list[str], cities: list[str], crm_companies: list[dict]) -> None:
    """Setzt in_crm (sicher dasselbe Werk) bzw. crm_hint (Firma im CRM, Werk unklar).

    CRM-Namen haben oft die Form "Firma - Werk/Ort" ("Verallia - Wirges") oder "Firma - Konzern"
    ("Trakya Glass Bulgaria EAD - Sisecam"). Der erste Teil muss passen; der Zusatz wählt das Werk,
    wenn er einen Ort nennt. Passt der Name auf mehrere Werke und nennt keinen Ort, ist das Werk unklar.
    """
    noise = country_tokens()
    # Firmenname nur gegen Anlage/Betreiber vergleichen, nie gegen den Ort: sonst passt "City Glass"
    # auf jedes Werk in "10th of Ramadan City"
    tokens = [name_tokens(t) for t in texts]
    city_tokens = [name_tokens(c) - noise for c in cities]
    for row in rows:
        row["in_crm"], row["crm_hint"] = None, None
    for company in crm_companies:
        parts = [p for p in company["name"].split(" - ") if p.strip()]
        main = {t for t in name_tokens(parts[0]) if len(t) >= 2} - profile_check.GENERIC - noise if parts else set()
        if not main:
            continue
        extra = {t for t in set().union(*(profile_check.distinct(p) for p in parts[1:])) if len(t) >= 3} - noise - PLACE_STOP \
            if parts[1:] else set()
        hits = [i for i, t in enumerate(tokens) if main <= t]
        if not hits:
            continue
        by_place = [i for i in hits if extra & (city_tokens[i] | tokens[i])] if extra else []
        chosen = by_place or (hits if len(hits) == 1 else [])
        for i in chosen:
            rows[i]["in_crm"] = rows[i]["in_crm"] or company["name"]
        if not chosen:
            for i in hits:
                rows[i]["crm_hint"] = rows[i]["crm_hint"] or f"Firma im CRM als „{company['name']}“, Werk nicht angegeben"


# ---------- Register ----------

def enabled_codes(profile: dict, kind: str) -> list[str]:
    return [str(c["code"]) for c in profile.get("codes", []) if c.get("kind") == kind and c.get("enabled")]


def register_candidates(country: str, profile: dict, crm_companies: list[dict]) -> list[dict]:
    """Laufende Anlagen im Land. Mehrere Anlagen desselben Betreibers am selben Ort = ein Werk."""
    found = []
    ets_codes = enabled_codes(profile, "eu_ets")
    if ets_codes and country in eu_ets.COVERED_COUNTRIES:
        found += [c for c in eu_ets.installations(ets_codes, [country]) if c.active]
    subparts, naics = enabled_codes(profile, "epa_subpart"), enabled_codes(profile, "naics")
    if country == "USA" and (subparts or naics):
        found += epa.facilities(subparts, naics)

    plants: dict[tuple[str, str], dict] = {}
    for c in found:
        key = (" ".join(sorted(profile_check.distinct(c.company))), plain(c.city))
        if key in plants:
            plants[key]["installations"].append(c.name)
            continue
        reported = {y: v for y, v in c.emissions.items() if v}
        year = max(reported) if reported else None
        emissions = f"Geprüfte Emissionen {year}: {round(reported[year]):,} t CO2".replace(",", "'") if year else ""
        plants[key] = {
            "register": "EU-Emissionshandel" if c.source == "eu_ets" else "US-EPA GHGRP",
            "register_key": c.source_id, "installation": c.name, "operator": c.company, "city": c.city,
            "address": c.address, "activity": c.activity, "emissions": emissions, "warning": c.warning,
            "url": c.evidence_url, "installations": [c.name],
        }

    rows = sorted(plants.values(), key=lambda p: (p["operator"].lower(), p["city"].lower()))
    for i, row in enumerate(rows, 1):
        row["id"] = f"R{i}"
    mark_in_crm(rows, [" ".join([r["installation"], r["operator"]]) for r in rows],
                [" ".join([r["city"], r["address"]]) for r in rows], crm_companies)
    return rows


# ---------- Antigravity als Finder ----------

def fetch_text(url: str) -> str | None:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; quote check)"})
        with urllib.request.urlopen(req, timeout=25) as resp:
            raw = resp.read(3_000_000)
            charset = resp.headers.get_content_charset() or "utf-8"
    except Exception:
        return None
    text = raw.decode(charset, errors="replace")
    text = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", text)
    return plain(re.sub(r"(?s)<[^>]+>", " ", text))


def quote_found(quote: str, url: str) -> bool | None:
    """True = Zitat steht auf der Seite, False = nicht, None = Seite nicht ladbar."""
    page = fetch_text(url)
    if page is None:
        return None
    wanted = plain(quote).strip(' ."\'')
    if len(wanted) < 10:
        return False
    if wanted in page:
        return True
    # Lange Zitate: genügt, wenn ein zusammenhängendes Stück von 60 Zeichen vorkommt (Zeilenumbrüche, Kürzel)
    return len(wanted) > 80 and any(wanted[i:i + 60] in page for i in range(0, len(wanted) - 60, 20))


def mark_agy(rows: list[dict], crm_companies: list[dict]) -> None:
    # "Firma (Kürzel) – Werk in Ort": Firmenteil für den Namen, der Rest zählt als Ortsangabe
    parts = [re.split(r"\s[-–—]\s", r["name"], maxsplit=1) for r in rows]
    mark_in_crm(rows, [p[0] for p in parts], [" ".join([r["city"], *p[1:]]) for r, p in zip(rows, parts)], crm_companies)


def profile_key(profile: dict, settings: dict) -> str:
    # Auftragstext gehört dazu: Ändert er sich (z. B. Werke im Bau), wird die Liste neu erstellt
    basis = json.dumps([settings.get("commodity"), [i.get("name") for i in profile.get("industries", [])], AGY_TASK],
                       ensure_ascii=False)
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:12]


def cached_agy(country: str, key: str) -> dict | None:
    path = AGY_CACHE / f"antigravity-{safe_name(country)}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if data.get("profile_key") != key or time.time() - data.get("created", 0) > AGY_CACHE_DAYS * 86400:
        return None
    return data


def store_agy(country: str, key: str, rows: list[dict], note: str) -> None:
    AGY_CACHE.mkdir(parents=True, exist_ok=True)
    data = {"created": time.time(), "profile_key": key, "note": note, "rows": rows}
    (AGY_CACHE / f"antigravity-{safe_name(country)}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def antigravity_candidates(country: str, profile: dict, settings: dict, crm_companies: list[dict]) -> tuple[list[dict] | None, str]:
    industries = "\n".join(f"- {i['name']}: {i.get('reason', '')}" for i in profile.get("industries", [])) or "- (keine)"
    commodity = settings.get("commodity") or "Rohstoff"
    reply = agy_bridge.ask(AGY_TASK.format(commodity=commodity, country=country, industries=industries),
                           timeout_s=20 * 60, label=f"finder-{safe_name(country)}")
    if not reply.ok:
        return None, f"Antigravity hat nicht geantwortet: {reply.error}"
    if any(r.get("none") for r in reply.rows):
        note = next((str(r.get("reason") or "") for r in reply.rows if r.get("none")), "")
        return [], f"Antigravity: keine Werke im Land. {note}".strip()

    rows, seen = [], set()
    for r in reply.rows[:MAX_AGY_ROWS]:
        name = str(r.get("name") or "").strip()[:300]
        url = str(r.get("evidence_url") or r.get("website") or "").strip()
        if not name or not url.startswith("http"):
            continue
        key = plain(name)
        if key in seen:
            continue
        seen.add(key)
        quote = str(r.get("quote") or "").strip()[:1000]
        rows.append({
            "name": name, "city": str(r.get("city") or "").strip()[:200],
            "website": str(r.get("website") or "").strip()[:500], "industry": str(r.get("industry") or "").strip()[:200],
            "evidence_url": url[:1000], "quote": quote, "operating": str(r.get("operating") or "").strip()[:1000],
            "quote_verified": quote_found(quote, url) if quote else False,
        })
    for i, row in enumerate(rows, 1):
        row["id"] = f"A{i}"
    mark_agy(rows, crm_companies)
    ok = sum(1 for r in rows if r["quote_verified"])
    return rows, f"Antigravity: {len(rows)} Werke gefunden, bei {ok} das Zitat auf der Seite wiedergefunden ({reply.seconds} s)."


# ---------- Vorbereitung eines Landes ----------

def prepare(country: str, with_agy: bool = True, workdir: Path = WORKDIR) -> list[str]:
    """Baut beide Listen für das Land. Gibt kurze Meldungen fürs Protokoll zurück."""
    info = search_api.api("GET", "/profile")
    profile, messages = info.get("profile") or {}, []
    (workdir / "sources").mkdir(parents=True, exist_ok=True)
    for kind in ("register", "antigravity"):
        source_file(kind, country, workdir).unlink(missing_ok=True)
    if not profile or not info.get("confirmed_at"):
        return ["Kein bestätigtes Rohstoff-Profil: ohne Register und ohne Antigravity-Liste gesucht."]

    status, ctx = search_api.request("GET", "/countries", query={"country": country})
    crm = (ctx.get("crm_companies") or []) if status == 200 else []

    try:
        reg = register_candidates(country, profile, crm)
        source_file("register", country, workdir).write_text(json.dumps(reg, ensure_ascii=False, indent=1), encoding="utf-8")
        if country in eu_ets.COVERED_COUNTRIES or country == "USA":
            new = sum(1 for r in reg if not r["in_crm"])
            messages.append(f"Register: {len(reg)} laufende Werke im Land, davon {new} noch nicht im CRM.")
        else:
            messages.append("Register: für dieses Land gibt es kein abgedecktes Register.")
    except Exception as err:  # Register nicht erreichbar: ohne weiter
        messages.append(f"Register nicht verfügbar ({type(err).__name__}): ohne Registerliste gesucht.")

    if with_agy:
        settings = info.get("settings") or {}
        key = profile_key(profile, settings)
        cached = cached_agy(country, key)
        if cached:
            agy = cached["rows"]
            mark_agy(agy, crm)  # CRM hat sich seither geändert: neu abgleichen
            day = time.strftime("%d.%m.%Y", time.localtime(cached["created"]))
            note = f"Antigravity-Liste vom {day} wiederverwendet ({len(agy)} Werke, {sum(1 for r in agy if not r['in_crm'])} nicht im CRM), keine neue Suche."
        else:
            agy, note = antigravity_candidates(country, profile, settings, crm)
            if agy is not None:
                store_agy(country, key, agy, note)
        source_file("antigravity", country, workdir).write_text(json.dumps(agy or [], ensure_ascii=False, indent=1), encoding="utf-8")
        messages.append(note)
    return messages


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    country = sys.argv[sys.argv.index("--country") + 1]
    with_agy = "--no-agy" not in sys.argv
    if with_agy and not os.environ.get("AGY_SESSION"):
        os.environ["AGY_SESSION"] = f"agy-src-{os.getpid()}"
    try:
        for m in prepare(country, with_agy):
            print(m)
    finally:
        if with_agy:
            agy_bridge.close()
    for kind in ("register", "antigravity"):
        path = source_file(kind, country)
        if path.exists():
            print(f"\n== {path}")
            for r in json.loads(path.read_text(encoding="utf-8")):
                if kind == "register":
                    print(f"{r['id']:>4} {r['operator']} | {r['installation']} | {r['city']} | {r['emissions']} | "
                          f"{'im CRM: ' + r['in_crm'] if r['in_crm'] else r.get('crm_hint') or 'NEU'}")
                else:
                    print(f"{r['id']:>4} {r['name']} | {r['city']} | Zitat {'OK' if r['quote_verified'] else r['quote_verified']} | "
                          f"{'im CRM: ' + r['in_crm'] if r['in_crm'] else 'NEU'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

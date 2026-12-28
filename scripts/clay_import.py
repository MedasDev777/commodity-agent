"""Holt die Clay-Liste: Kandidaten aus der Clay-Datenbank für jedes Land, und lädt sie ins CRM.

    python3 scripts/clay_import.py                 # alle Länder (wird von run_search.py aufgerufen)
    python3 scripts/clay_import.py --country Bulgarien --dry-run

Die Bedingung (clay_query) steht im CRM unter Firmensuche → Einstellungen; das Land
setzt dieses Skript pro Abfrage dazu. Es holt ALLE Firmen, jeder Grösse.

Das Konto liefert höchstens 50 Treffer pro Suche. Darum teilt das Skript jede Suche
mit mehr Treffern weiter auf, bis jede Teilsuche unter 50 bleibt:
  1. nach Firmengrösse (alle Klassen und "ohne Angabe")
  2. nach Gründungsjahr (Zeiträume und "ohne Angabe"), Zeiträume werden halbiert
     bis hinunter auf ein einzelnes Jahr
Nur was dann noch über 50 liegt, wird abgeschnitten und als unvollständig gemeldet.

Suchen kosten bei Clay keine Credits, aber Trefferkontingent. Das Skript hört auf,
bevor weniger als 15 % des Kontingents übrig wären.
"""

import hashlib
import json
import re
import unicodedata
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import search_api  # noqa: E402

CLAY = str(Path.home() / ".local" / "bin" / "clay")
PAGE = 50
SIZES = ["1", "2-10", "11-50", "51-200", "201-500", "501-1,000", "1,001-5,000", "5,001-10,000", "10,001+"]
YEAR_RANGES = [(1000, 1949), (1950, 1979), (1980, 1999), (2000, 2009), (2010, 2014), (2015, 2019), (2020, 2100)]
RESERVE = 0.15
INTENT = "Build a per-country candidate list of glass manufacturers for a dolomite supplier"


PROGRESS = Path(__file__).resolve().parent.parent / "data" / "clay-progress.json"
RETRY_CODES = ("network_timeout", "network_error", "server_error", "rate_limited")
RETRY_WAITS = [15, 60, 180]


class QuotaLow(Exception):
    pass


def load_progress(query_hash: str) -> set[str]:
    """Länder, die mit genau dieser Abfrage schon geholt wurden (spart Kontingent bei Neustart)."""
    try:
        data = json.loads(PROGRESS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    return set(data.get("done", [])) if data.get("query") == query_hash else set()


def save_progress(query_hash: str, done: set[str]) -> None:
    PROGRESS.parent.mkdir(exist_ok=True)
    PROGRESS.write_text(json.dumps({"query": query_hash, "done": sorted(done)}, ensure_ascii=False), encoding="utf-8")


def sort_name(country: str) -> str:
    return unicodedata.normalize("NFKD", country).encode("ascii", "ignore").decode().lower()


def log(message: str) -> None:
    print(f"{datetime.now(timezone.utc).strftime('%H:%M:%S')} {message}", flush=True)


def clay(*args: str) -> dict:
    """Ruft die Clay-CLI auf; kurze Netz- oder Serverfehler werden bis zu dreimal wiederholt."""
    for wait in RETRY_WAITS + [None]:
        try:
            return _clay_once(*args)
        except RuntimeError as err:
            if wait is None or not str(err).startswith(RETRY_CODES):
                raise
            log(f"   Clay-Fehler, neuer Versuch in {wait} s: {str(err)[:120]}")
            time.sleep(wait)
    raise RuntimeError("unreachable")


def _clay_once(*args: str) -> dict:
    proc = subprocess.run([CLAY, *args, "--intent", INTENT], capture_output=True, text=True, encoding="utf-8",
                          stdin=subprocess.DEVNULL, timeout=180)
    if proc.returncode != 0:
        try:
            error = json.loads(proc.stderr).get("error", {})
        except ValueError:
            error = {"code": "unknown", "message": proc.stderr.strip()[-500:]}
        raise RuntimeError(f"{error.get('code')}: {error.get('message')}")
    return json.loads(proc.stdout)


def search(where: str) -> tuple[list[dict], bool, dict | None]:
    created = clay("searches", "query-mode", "create", "--query", f"select from companies where {where}")
    result = clay("searches", "query-mode", "run", created["searchId"], "--limit", str(PAGE))
    return result.get("data") or [], bool(result.get("hasMore")), result.get("periodQuota")


LAST_QUOTA: dict = {}


def check_quota(quota: dict | None) -> None:
    if quota:
        LAST_QUOTA.update(quota)
    if quota and quota.get("limit"):
        if quota["remaining"] - PAGE < quota["limit"] * RESERVE:
            raise QuotaLow(f"Clay-Kontingent fast aufgebraucht: {quota['remaining']} von {quota['limit']} übrig, "
                           f"erneuert sich ab {quota.get('resetsAt', '?')[:10]}.")


def to_row(c: dict) -> dict:
    return {
        "clay_company_id": c.get("clay_company_id"),
        "name": c.get("name") or c.get("domain") or "?",
        "domain": c.get("domain"),
        "linkedin_url": c.get("linkedin_url"),
        "industry": c.get("industry"),
        "size": c.get("size"),
        "annual_revenue": c.get("annual_revenue"),
        "location": c.get("location"),
        "description": (c.get("description") or "")[:4000] or None,
    }


def fetch_all(where: str, level: int = 0) -> tuple[list[dict], list[str]]:
    """Holt alle Treffer einer Bedingung. Teilt auf, solange eine Suche mehr als 50 hat.

    Gibt (Treffer, abgeschnittene Teilsuchen) zurück. level 0 = noch nicht aufgeteilt,
    1 = nach Grösse aufgeteilt, 2 = nach Gründungsjahr aufgeteilt.
    """
    rows, more, quota = search(where)
    check_quota(quota)
    if not more:
        return rows, []
    parts: list[str]
    if level == 0:
        parts = [f'{where} and company_size = "{size}"' for size in SIZES] + [f"{where} and company_size is_null"]
    elif level == 1:
        parts = [f"{where} and year_founded >= {a} and year_founded <= {b}" for a, b in YEAR_RANGES]
        parts.append(f"{where} and year_founded is_null")
    else:
        match = re.search(r"year_founded >= (\d+) and year_founded <= (\d+)$", where)
        if not match or match.group(1) == match.group(2):
            return rows, [where]  # nicht weiter teilbar: abgeschnitten
        a, b = int(match.group(1)), int(match.group(2))
        mid = (a + b) // 2
        stem = where[:match.start()]
        parts = [f"{stem}year_founded >= {a} and year_founded <= {mid}",
                 f"{stem}year_founded >= {mid + 1} and year_founded <= {b}"]
    all_rows, cut = list(rows), []
    for part in parts:
        part_rows, part_cut = fetch_all(part, min(level + 1, 2))
        all_rows += part_rows
        cut += part_cut
    return all_rows, cut


def import_country(country: str, clay_name: str, condition: str, dry_run: bool) -> tuple[int, bool]:
    """Gibt (Anzahl Firmen, abgeschnitten?) zurück."""
    # Gleich nach Grösse aufgeteilt beginnen: spart die erste Suche, die bei grossen Ländern
    # 50 Treffer kostet und danach ohnehin aufgeteilt würde. Leere Suchen kosten nichts.
    base = f'locations.any(country_name = "{clay_name}") and ({condition})'
    rows, cut = [], []
    for part in [f'{base} and company_size = "{size}"' for size in SIZES] + [f"{base} and company_size is_null"]:
        part_rows, part_cut = fetch_all(part, level=1)
        rows += part_rows
        cut += part_cut
    for where in cut:
        log(f"   abgeschnitten (über 50 trotz Aufteilung): {where[-120:]}")
    unique = {str(r.get("clay_company_id")): to_row(r) for r in rows if r.get("clay_company_id")}
    if unique and not dry_run:
        items = list(unique.values())
        for i in range(0, len(items), 500):
            search_api.api("POST", "/clay", {"country": country, "rows": items[i:i + 500]})
    return len(unique), bool(cut)


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    dry_run = "--dry-run" in sys.argv
    only = sys.argv[sys.argv.index("--country") + 1] if "--country" in sys.argv else None

    config = search_api.api("GET", "/config")
    condition = (config["settings"].get("clay_query") or "").strip()
    if not condition:
        search_api.api("PATCH", "/clay", {"status": "failed", "message": "Keine Clay-Abfrage eingestellt."})
        return 1

    countries = [c for c in config["countries"] if c["clay_name"] and (not only or c["country"] == only)]
    # Wichtige Länder zuerst: reicht das Kontingent nicht für alle, fehlen nur die unwichtigen.
    countries.sort(key=lambda c: (c.get("tier") or 9, sort_name(c["country"])))
    query_hash = hashlib.sha256(condition.encode("utf-8")).hexdigest()[:16]
    already = load_progress(query_hash)
    if already:
        log(f"{len(already)} Länder wurden mit dieser Abfrage schon geholt und werden übersprungen.")
    if not dry_run:
        search_api.api("PATCH", "/clay", {"status": "running", "message": f"0 von {len(countries)} Ländern"})

    total, truncated, done = 0, [], 0
    try:
        for c in countries:
            if c["country"] in already:
                done += 1
                continue
            count, cut = import_country(c["country"], c["clay_name"], condition, dry_run)
            total += count
            done += 1
            if not dry_run:
                already.add(c["country"])
                save_progress(query_hash, already)
            if cut:
                truncated.append(c["country"])
            if count:
                left = f", Kontingent übrig {LAST_QUOTA['remaining']}" if LAST_QUOTA else ""
                log(f"{c['country']}: {count}{' (abgeschnitten)' if cut else ''}{left}")
            if not dry_run and done % 10 == 0:
                search_api.api("PATCH", "/clay", {"status": "running",
                                                  "message": f"{done} von {len(countries)} Ländern, {total} Firmen"})
            time.sleep(0.3)
    except QuotaLow as low:
        message = f"Abgebrochen nach {done} von {len(countries)} Ländern ({total} Firmen). {low}"
        log(message)
        if not dry_run:
            search_api.api("PATCH", "/clay", {"status": "failed", "message": message})
        return 1
    except Exception as err:  # Clay- oder CRM-Fehler
        message = f"Fehler nach {done} von {len(countries)} Ländern ({total} Firmen): {err}"
        log(message)
        if not dry_run:
            search_api.api("PATCH", "/clay", {"status": "failed", "message": message[:2000]})
        return 1

    message = f"{total} Firmen aus {len(countries)} Ländern abgefragt."
    if truncated:
        message += f" Trotz Aufteilung mehr als 50 in einer Teilsuche, daher unvollständig: {', '.join(truncated)}."
    log(message)
    if not dry_run:
        search_api.api("PATCH", "/clay", {"status": "ok", "message": message[:2000]})
    return 0


if __name__ == "__main__":
    sys.exit(main())

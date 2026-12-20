"""Holt die Clay-Liste: Kandidaten aus der Clay-Datenbank für jedes Land, und lädt sie ins CRM.

    python3 scripts/clay_import.py                 # alle Länder (wird von run_search.py aufgerufen)
    python3 scripts/clay_import.py --country Bulgarien --dry-run

Die Bedingung (clay_query) steht im CRM unter Firmensuche → Einstellungen; das Land
setzt dieses Skript pro Abfrage dazu, aufgeteilt nach Firmengrösse ab 51 Mitarbeitenden:
Werke mit eigener Schmelze sind praktisch nie kleiner, und das Konto liefert höchstens
50 Treffer pro Suche. Getestet an Bulgarien (20.12.2026): keine Grössenklasse abgeschnitten.

Suchen kosten bei Clay keine Credits, aber Trefferkontingent. Das Skript hört auf,
bevor weniger als 15 % des Kontingents übrig wären.
"""

import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import search_api  # noqa: E402

CLAY = str(Path.home() / ".local" / "bin" / "clay")
PAGE = 50
# Firmengrössen, die abgefragt werden. Kleinere Betriebe (1–50) schmelzen praktisch nie selbst Glas.
SIZES = ["51-200", "201-500", "501-1,000", "1,001-5,000", "5,001-10,000", "10,001+"]
RESERVE = 0.15
INTENT = "Build a per-country candidate list of glass manufacturers for a dolomite supplier"


class QuotaLow(Exception):
    pass


def log(message: str) -> None:
    print(f"{datetime.now(timezone.utc).strftime('%H:%M:%S')} {message}", flush=True)


def clay(*args: str) -> dict:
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


def check_quota(quota: dict | None) -> None:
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


def import_country(country: str, clay_name: str, condition: str, dry_run: bool) -> tuple[int, bool]:
    """Gibt (Anzahl Firmen, abgeschnitten?) zurück."""
    base = f'locations.any(country_name = "{clay_name}") and ({condition})'
    rows, truncated = [], False
    # Immer pro Grössenklasse: höchstens 50 Treffer je Suche, leere Suchen kosten nichts
    for size in SIZES:
        part, part_more, quota = search(f'{base} and company_size = "{size}"')
        check_quota(quota)
        rows += part
        truncated = truncated or part_more
    unique = {str(r.get("clay_company_id")): to_row(r) for r in rows if r.get("clay_company_id")}
    if unique and not dry_run:
        items = list(unique.values())
        for i in range(0, len(items), 500):
            search_api.api("POST", "/clay", {"country": country, "rows": items[i:i + 500]})
    return len(unique), truncated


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
    if not dry_run:
        search_api.api("PATCH", "/clay", {"status": "running", "message": f"0 von {len(countries)} Ländern"})

    total, truncated, done = 0, [], 0
    try:
        for c in countries:
            count, cut = import_country(c["country"], c["clay_name"], condition, dry_run)
            total += count
            done += 1
            if cut:
                truncated.append(c["country"])
            if count:
                log(f"{c['country']}: {count}{' (abgeschnitten)' if cut else ''}")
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
        message += f" Mehr als 50 pro Grössenklasse, daher unvollständig: {', '.join(truncated)}."
    log(message)
    if not dry_run:
        search_api.api("PATCH", "/clay", {"status": "ok", "message": message[:2000]})
    return 0


if __name__ == "__main__":
    sys.exit(main())

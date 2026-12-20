"""Werkzeug des Such-Agents für das CRM. Die Lauf-ID setzt run_search.py (SEARCH_RUN_ID).

    python3 tools/search_crm.py context "<Land>"
        Suchbeschreibung, Firmen im CRM, Clay-Kandidaten und früher abgelehnte Firmen des Landes
    python3 tools/search_crm.py status
        Wie viele Firmen dieser Lauf noch eintragen darf, und ob er abgebrochen wurde
    python3 tools/search_crm.py log "<Land>" "<was du gerade tust>"
        Kurzer Eintrag ins Protokoll, damit das Team sieht, wie du arbeitest
    python3 tools/search_crm.py add --country "<Land>" --name "<Firma>" --website <url> --reason "<Begründung>" --source <url> [--source <url> ...] [--uncertain] [--clay-id <id>] --found-by own|clay
        Passende Firma mit Status „Recherchiert“ eintragen (das CRM prüft selbst auf Doppelte)
    python3 tools/search_crm.py reject --country "<Land>" --name "<Firma>" --reason "<warum nicht>" [--website <url>] [--clay-id <id>]
        Geprüfte, aber unpassende Firma festhalten, damit sie nicht wieder geprüft wird
    python3 tools/search_crm.py exhausted --country "<Land>" --reason "<was gesucht und geprüft wurde>"
        Land als erschöpft markieren: Es gibt dort keine weiteren passenden Firmen

Antwortet immer mit einer JSON-Zeile. Exit-Code 1 bei Ablehnung durch das CRM.
"""

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import search_api  # noqa: E402

RUN_ID = os.environ.get("SEARCH_RUN_ID", "")


def out(status: int, data: dict, ok: tuple[int, ...] = (200, 201)) -> None:
    print(json.dumps({"http_status": status, **data}, ensure_ascii=False))
    if status not in ok:
        sys.exit(1)


def need_run() -> str:
    if not RUN_ID:
        sys.exit("Fehler: SEARCH_RUN_ID fehlt. Dieses Werkzeug läuft nur innerhalb eines Suchlaufs.")
    return RUN_ID


def cmd_context(country: str) -> None:
    status, data = search_api.request("GET", "/countries", query={"country": country})
    if status != 200:
        out(status, data)
    _, cfg = search_api.request("GET", "/config")
    data["search_description"] = (cfg.get("settings") or {}).get("description")
    data["origin"] = (cfg.get("settings") or {}).get("origin")
    # Die Clay-Kandidaten gibt es erst nach der eigenen Recherche (Befehl clay), damit
    # messbar bleibt, was Claude selbst findet und was nur Clay kennt.
    data["clay_candidates_count"] = len(data.pop("clay_candidates", None) or [])
    print(json.dumps(data, ensure_ascii=False, indent=1))


def own_notes(country: str) -> Path:
    safe = "".join(ch if ch.isalnum() else "_" for ch in country)
    return Path(os.environ.get("SEARCH_WORKDIR", ".")) / "notes" / f"eigene-recherche-{safe}.md"


def cmd_clay(country: str) -> None:
    notes = own_notes(country)
    if not notes.exists() or notes.stat().st_size < 20:
        print(json.dumps({"error": "own_research_missing",
                          "hint": f"Zuerst die Firmen aus deiner eigenen Recherche in {notes.relative_to(notes.parent.parent)} festhalten."},
                         ensure_ascii=False))
        sys.exit(1)
    status, data = search_api.request("GET", "/countries", query={"country": country})
    if status != 200:
        out(status, data)
    print(json.dumps({"clay_candidates": data.get("clay_candidates") or []}, ensure_ascii=False, indent=1))


def cmd_status() -> None:
    status, data = search_api.request("GET", f"/runs/{need_run()}")
    out(status, data)


def cmd_log(country: str, message: str) -> None:
    status, data = search_api.request("POST", f"/runs/{need_run()}/events",
                                      {"kind": "info", "country": country, "message": message[:4000]})
    out(status, data)


def cmd_add(args: argparse.Namespace) -> None:
    body = {
        "run_id": need_run(),
        "country": args.country,
        "name": args.name,
        "website": args.website,
        "reason": args.reason,
        "sources": args.source,
        "uncertain": args.uncertain,
        "clay_company_id": args.clay_id,
        "found_by": args.found_by,
    }
    status, data = search_api.request("POST", "/companies", body)
    out(status, data)


def cmd_reject(args: argparse.Namespace) -> None:
    status, data = search_api.request("POST", f"/runs/{need_run()}/events", {
        "kind": "rejected",
        "country": args.country,
        "company_name": args.name,
        "website": args.website,
        "message": args.reason,
    })
    if status == 201 and args.clay_id:
        search_api.request("POST", "/clay/verdict",
                           {"clay_company_id": args.clay_id, "verdict": "no_fit", "note": args.reason[:2000]})
    out(status, data)


def cmd_exhausted(country: str, reason: str) -> None:
    status, data = search_api.request("PATCH", "/countries",
                                      {"country": country, "status": "exhausted", "status_reason": reason, "searched": True})
    if status == 200:
        search_api.request("POST", f"/runs/{need_run()}/events",
                           {"kind": "country_exhausted", "country": country, "message": reason[:4000]})
    out(status, data)


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("context")
    p.add_argument("country")
    p = sub.add_parser("clay")
    p.add_argument("country")
    sub.add_parser("status")
    p = sub.add_parser("log")
    p.add_argument("country")
    p.add_argument("message")
    p = sub.add_parser("add")
    p.add_argument("--country", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--website", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--source", action="append", required=True)
    p.add_argument("--uncertain", action="store_true")
    p.add_argument("--clay-id")
    p.add_argument("--found-by", choices=["own", "clay"], required=True)
    p = sub.add_parser("reject")
    p.add_argument("--country", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--website")
    p.add_argument("--clay-id")
    p = sub.add_parser("exhausted")
    p.add_argument("--country", required=True)
    p.add_argument("--reason", required=True)

    args = parser.parse_args()
    if args.cmd == "context":
        cmd_context(args.country)
    elif args.cmd == "clay":
        cmd_clay(args.country)
    elif args.cmd == "status":
        cmd_status()
    elif args.cmd == "log":
        cmd_log(args.country, args.message)
    elif args.cmd == "add":
        cmd_add(args)
    elif args.cmd == "reject":
        cmd_reject(args)
    elif args.cmd == "exhausted":
        cmd_exhausted(args.country, args.reason)


if __name__ == "__main__":
    main()

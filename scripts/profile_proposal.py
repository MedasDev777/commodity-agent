"""Rohstoff-Profil vorschlagen: Claude und Antigravity unabhängig, danach mechanische Prüfung.

    python3 scripts/profile_proposal.py            # wird von run_search.py gestartet (Knopf im CRM)
    python3 scripts/profile_proposal.py --check    # nur die Prüfung des bestehenden Profils wiederholen
    python3 scripts/profile_proposal.py --dry-run  # alles berechnen, nichts speichern

Keine Diskussionsrunden. Was beide vorschlagen, gilt als Konsens. Was nur einer vorschlägt,
entscheidet die mechanische Prüfung (amtliche Liste, Probeabfrage). Das Team bestätigt im CRM.
"""

import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agy_bridge  # noqa: E402
import profile_check  # noqa: E402
import search_api  # noqa: E402
import usage  # noqa: E402
from run_agent import PROBLEM_MESSAGES, classify_problem, preflight  # noqa: E402
from sources import epa, eu_ets  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
WORKDIR = Path.home() / ".profile-work"
TURNS, TIMEOUT_S = 60, 30 * 60
DRY_RUN = "--dry-run" in sys.argv
CHECK_ONLY = "--check" in sys.argv
LOG_DIR = ROOT / "logs" / "search"
METER: usage.Meter | None = None
CODE_FIELDS = {"nace": "nace", "eu_ets": "eu_ets", "epa_subparts": "epa_subpart", "naics": "naics"}


def log(message: str) -> None:
    print(f"{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')} {message}", flush=True)


def progress(message: str, status: str = "running") -> None:
    if status != "running" and METER:
        message = f"{message} {METER.report()}"
    log(message)
    if not DRY_RUN:
        try:
            search_api.api("PATCH", "/profile", {"status": status, "message": message[:4000]})
        except RuntimeError as err:
            log(f"WARNUNG: Status nicht gemeldet: {err}")


def task_text(info: dict) -> str:
    s = info["settings"]
    buyers = "\n".join(f"- {b['name']} ({b['country']})" for b in info["known_buyers"]) or "- keine angegeben"
    return (f"Rohstoff: {s['commodity']}\nQualität: {s.get('commodity_quality') or 'nicht angegeben'}\n"
            f"Ursprung: {s['origin']} ({s['origin_country']})\nSuchbeschreibung:\n{s.get('description') or '-'}\n\n"
            f"Bekannte Abnehmer:\n{buyers}")


def official_lists() -> dict:
    return {"eu_ets": {k: v for k, v in eu_ets.activities().items() if k.isdigit() and 20 <= int(k) <= 47},
            "epa_subparts": epa.subparts()}


def run_claude(prompt: str, model: str | None) -> str | None:
    args = ["claude", "-p", prompt, "--output-format", "json", "--max-turns", str(TURNS)]
    if model:
        args += ["--model", model]
    env = {k: os.environ[k] for k in ("HOME", "PATH", "LANG", "USER") if k in os.environ}
    env.setdefault("LANG", "C.UTF-8")
    if search_api.ENV.get("ANTHROPIC_API_KEY"):
        env["ANTHROPIC_API_KEY"] = search_api.ENV["ANTHROPIC_API_KEY"]
    # Langlebiger Schlüssel aus `claude setup-token`: läuft nicht nach Tagen ab wie die Anmeldung
    if search_api.ENV.get("CLAUDE_CODE_OAUTH_TOKEN"):
        env["CLAUDE_CODE_OAUTH_TOKEN"] = search_api.ENV["CLAUDE_CODE_OAUTH_TOKEN"]
    try:
        proc = subprocess.run(args, cwd=WORKDIR, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, encoding="utf-8", timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return f"Claude hat das Zeitlimit von {TIMEOUT_S // 60} Minuten überschritten."
    (LOG_DIR / "claude-profile.json").write_text(proc.stdout, encoding="utf-8")
    (LOG_DIR / "claude-profile.stderr").write_text(proc.stderr, encoding="utf-8")
    if METER:
        METER.add_claude(usage.parse_claude_output(proc.stdout))
    kind = classify_problem(f"{proc.stdout}\n{proc.stderr}") if proc.returncode != 0 else None
    return PROBLEM_MESSAGES[kind] if kind else None


AGY_PROMPT = """Du schlägst für einen Rohstofflieferanten vor, welche Branchen den Rohstoff kaufen und mit welchen amtlichen
Codes man diese Abnehmer findet. Recherchiere mit Websuche und Browser, was du nicht sicher weisst.

{task}

Regeln: Alle Branchen, die den Rohstoff in nennenswerter Menge verbrauchen (nicht nur handeln), mit grobem Anteil in
Prozent und Begründung auf Deutsch (1-2 Sätze). Codes nur, wenn du sie kennst oder geprüft hast, nie erfinden; leere
Liste ist besser als ein falscher Code. nace = NACE Rev. 2 mit Punkt (z. B. "23.13"). eu_ets = Tätigkeitscodes des
EU-Emissionshandels, nur aus dieser Liste: {eu_ets}. epa_subparts = Buchstaben der US-EPA-Subparts aus dieser Liste:
{epa}. naics = NAICS 2022, 6-stellig. Warencodes (HS) des Rohstoffs selbst 6-stellig; ohne eigenen Code den Sammelcode.

Im Antwortblock je Branche eine Datenzeile:
{{"type": "industry", "name": "<Branche>", "share_pct": <Zahl>, "reason": "<Begründung>", "nace": [...], "eu_ets": [...], "epa_subparts": [...], "naics": [...]}}
und je Warencode eine Datenzeile:
{{"type": "hs", "code": "<6 Ziffern>", "reason": "<Begründung>"}}"""


def clean_industry(row: dict) -> dict | None:
    name = str(row.get("name") or "").strip()
    if not name:
        return None
    out = {"name": name[:120], "share_pct": row.get("share_pct") if isinstance(row.get("share_pct"), (int, float)) else None,
           "reason": str(row.get("reason") or "").strip()[:500]}
    for field in CODE_FIELDS:
        values = row.get(field) or []
        out[field] = [str(v).strip() for v in values if str(v).strip()][:10] if isinstance(values, list) else []
    return out


def parse_proposal(industries: list, hs: list) -> dict:
    return {"industries": [i for r in industries if isinstance(r, dict) and (i := clean_industry(r))],
            "hs_codes": [{"code": str(r.get("code") or "").strip(), "reason": str(r.get("reason") or "").strip()[:500]}
                         for r in hs if isinstance(r, dict) and r.get("code")]}


def merge(claude: dict, agy: dict) -> tuple[list[dict], list[dict]]:
    """Codes beider Vorschläge zusammenführen: wer hat ihn vorgeschlagen, für welche Branche."""
    codes: dict[tuple[str, str], dict] = {}

    def add(kind: str, code: str, by: str, industry: str = "", reason: str = "") -> None:
        key = (kind, profile_check.normalize(kind, code))
        if not key[1]:
            return
        entry = codes.setdefault(key, {"kind": kind, "code": code, "proposed_by": [], "industries": [], "reasons": []})
        if by not in entry["proposed_by"]:
            entry["proposed_by"].append(by)
        if industry and industry not in entry["industries"]:
            entry["industries"].append(industry)
        if reason:
            entry["reasons"].append(f"{by}: {reason}"[:400])

    industries = []
    for by, proposal in (("claude", claude), ("antigravity", agy)):
        for ind in proposal["industries"]:
            industries.append({**{k: ind[k] for k in ("name", "share_pct", "reason")}, "proposed_by": by})
            for field, kind in CODE_FIELDS.items():
                for code in ind[field]:
                    add(kind, code, by, ind["name"])
        for hs in proposal["hs_codes"]:
            add("hs", hs["code"], by, reason=hs["reason"])
    return industries, list(codes.values())


def finish_codes(codes: list[dict]) -> None:
    """Status nach Konsens und Prüfung; aktiv sind nur geprüfte Codes."""
    for c in codes:
        both = len(c["proposed_by"]) == 2
        c["consensus"] = both
        if c["status"] == "rejected":
            c["enabled"] = False
        elif c["status"] == "warning":
            c["enabled"] = both
        else:
            c["enabled"] = True


def references(info: dict) -> list[dict]:
    refs = [{**b, "kind": "bekannter Abnehmer"} for b in info["known_buyers"]]
    refs += [{**c, "kind": f"CRM ({c['status']})"} for c in info["crm_companies"]]
    return refs


def main() -> int:
    global LOG_DIR, METER
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    LOG_DIR = ROOT / "logs" / "search" / f"profile-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    info = search_api.api("GET", "/profile")
    settings = info["settings"]
    os.environ["SEARCH_RESEARCH_MODEL"] = settings.get("research_model") or "gemini-4-neon-medium"
    started = time.time()
    METER = usage.Meter()
    mode = "check" if CHECK_ONLY or info.get("mode") == "check" else "propose"

    try:
        if mode == "check":
            profile = info.get("profile") or {}
            if not profile.get("codes"):
                progress("Es gibt noch kein Profil zum Prüfen. Zuerst „Profil vorschlagen“.", "failed")
                return 1
            progress("Prüfe das bestehende Profil erneut (Codes, Probeabfragen, bekannte Firmen).")
            enabled = [c for c in profile["codes"] if c.get("enabled")]
            result = profile_check.check([dict(c) for c in enabled], references(info), settings.get("origin_english", ""))
            checked = {(c["kind"], c["code"]): c for c in result["codes"]}
            for c in profile["codes"]:
                c.update({k: v for k, v in checked.get((c["kind"], c["code"]), {}).items()
                          if k in ("label", "probe", "probe_note", "status", "check_note")})
            profile["recall"], profile["checked_at"] = result["recall"], result["checked_at"]
        else:
            progress("Schritt 1 von 3: Claude schlägt Abnehmerbranchen und Codes vor.")
            problem = preflight(settings, need_agy=True)
            if problem:
                progress(problem, "failed")
                return 1
            lists = official_lists()
            shutil.rmtree(WORKDIR, ignore_errors=True)
            (WORKDIR / ".claude").mkdir(parents=True)
            (WORKDIR / "notes").mkdir()
            shutil.copy(ROOT / "search" / "profile" / "CLAUDE.md", WORKDIR / "CLAUDE.md")
            shutil.copy(ROOT / "search" / "profile" / "settings.json", WORKDIR / ".claude" / "settings.json")
            (WORKDIR / "notes" / "task.md").write_text(task_text(info), encoding="utf-8")
            (WORKDIR / "notes" / "lists.json").write_text(json.dumps(lists, ensure_ascii=False, indent=1), encoding="utf-8")
            problem = run_claude("Vorschlag. Erstelle das Rohstoff-Profil nach CLAUDE.md. Der Auftrag steht in notes/task.md.",
                                 settings.get("model"))
            if problem:
                progress(problem, "failed")
                return 1
            try:
                raw = json.loads((WORKDIR / "notes" / "claude.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raw = {}
            claude = parse_proposal(raw.get("industries") or [], raw.get("hs_codes") or [])
            if not claude["industries"]:
                progress("Claude hat keinen lesbaren Vorschlag geschrieben. Abgebrochen, nichts gespeichert.", "failed")
                return 1

            progress(f"Schritt 2 von 3: Antigravity schlägt unabhängig vor (Claude: {len(claude['industries'])} Branchen).")
            prompt = AGY_PROMPT.format(task=task_text(info), eu_ets=json.dumps(lists["eu_ets"], ensure_ascii=False),
                                       epa=json.dumps(lists["epa_subparts"], ensure_ascii=False))
            reply = agy_bridge.ask(prompt, timeout_s=15 * 60, label="profile")
            if not reply.ok:
                progress(f"Antigravity hat keinen Vorschlag geliefert ({reply.error}). Ohne Gegenvorschlag wird nichts "
                         f"gespeichert.", "failed")
                return 1
            agy = parse_proposal([r for r in reply.rows if r.get("type") == "industry"],
                                 [r for r in reply.rows if r.get("type") == "hs"])
            if not agy["industries"]:
                progress("Antigravitys Antwort enthielt keine Branchen. Abgebrochen, nichts gespeichert.", "failed")
                return 1

            industries, codes = merge(claude, agy)
            progress(f"Schritt 3 von 3: mechanische Prüfung von {len(codes)} Codes (amtliche Listen, Probeabfragen, "
                     f"bekannte Firmen).")
            result = profile_check.check(codes, references(info), settings.get("origin_english", ""))
            finish_codes(result["codes"])
            profile = {"version": 1, "industries": industries, "codes": result["codes"], "recall": result["recall"],
                       "checked_at": result["checked_at"], "created_at": result["checked_at"]}

        (LOG_DIR / "profile.json").write_text(json.dumps(profile, ensure_ascii=False, indent=1), encoding="utf-8")
        recall = profile["recall"]
        codes = profile["codes"]
        summary = (f"{sum(1 for c in codes if c.get('consensus'))} Codes im Konsens, "
                   f"{sum(1 for c in codes if not c.get('consensus') and c['status'] != 'rejected')} nur von einem Agenten "
                   f"und geprüft, {sum(1 for c in codes if c['status'] == 'rejected')} abgelehnt. "
                   f"Bekannte Firmen in den Registern gefunden: {recall['found']} von {recall['total']}"
                   f" ({recall['not_covered']} in Ländern ohne Register).")
        if DRY_RUN:
            log(f"Dry run, nichts gespeichert. {summary} Ergebnis in {LOG_DIR / 'profile.json'}")
            return 0
        search_api.api("POST", "/profile", {"profile": profile})
        minutes = max(1, int((time.time() - started) / 60))
        progress(f"Profil {'geprüft' if mode == 'check' else 'vorgeschlagen'} in {minutes} Minuten: {summary} "
                 f"Bitte im CRM ansehen und bestätigen.", "ok")
        return 0
    except BaseException as err:
        message = str(getattr(err, "code", None) or err) or type(err).__name__
        progress(f"Fehler: {message}"[:4000], "failed")
        return 1
    finally:
        agy_bridge.close()


if __name__ == "__main__":
    sys.exit(main())

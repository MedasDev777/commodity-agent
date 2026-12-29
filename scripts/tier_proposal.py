"""Stufenvorschlag für alle Länder ohne Stufe, als Konsens von Claude und Antigravity.

    python3 scripts/tier_proposal.py            # wird von run_search.py gestartet
    python3 scripts/tier_proposal.py --dry-run  # alles berechnen, nichts speichern

Ablauf mit festen Gesprächsregeln (Argumentieren ja, Hin und Her nein):
  1. Claude bewertet alle Länder (Claude-Code-Session mit Websuche)
  2. Antigravity bewertet dieselben Länder unabhängig, ohne Claudes Ergebnis
     (Cloud-Agent mit Browser über agy_bridge.py, Aufrufe macht dieses Skript)
  3. Vergleich:  gleich oder 1 Stufe Unterschied -> Konsens (höhere Priorität gilt)
                 2+ Stufen Unterschied          -> strittig
  4. Strittige Länder, Runde 1: Antigravity sieht Claudes Stufe und Begründung und
     nennt einmal seine endgültige Position (bleiben oder ändern, mit Grund)
  5. Noch strittig, Runde 2: Claude sieht beide endgültigen Positionen und entscheidet
     einmal. Danach ist Schluss.
  6. Speichern im CRM. Von Hand gesetzte Stufen überschreibt das CRM nie.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agy_bridge  # noqa: E402
import search_api  # noqa: E402
import usage  # noqa: E402
from run_agent import PROBLEM_MESSAGES, classify_problem, preflight  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
WORKDIR = Path.home() / ".tiers-work"
AGY_BATCH = 25              # Länder pro Antigravity-Auftrag
PROPOSE_TURNS, PROPOSE_TIMEOUT_S = 150, 75 * 60
DECIDE_TURNS, DECIDE_TIMEOUT_S = 60, 30 * 60
DRY_RUN = "--dry-run" in sys.argv
METER: usage.Meter | None = None


def log(message: str) -> None:
    print(f"{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')} {message}", flush=True)


def progress(message: str, status: str = "running") -> None:
    if status != "running" and METER:
        message = f"{message} {METER.report()}"
    log(message)
    if not DRY_RUN:
        try:
            search_api.api("PATCH", "/tiers", {"status": status, "message": message[:4000]})
        except RuntimeError as err:
            log(f"WARNUNG: Status nicht gemeldet: {err}")


def rules_text() -> str:
    """Die Bewertungsregeln stehen nur einmal, in search/tiers/CLAUDE.md. Antigravity bekommt denselben Text."""
    text = (ROOT / "search" / "tiers" / "CLAUDE.md").read_text(encoding="utf-8")
    return text.split("## Bewertungsregeln", 1)[1].split("\n## ", 1)[0].strip()


def task_text(settings: dict) -> str:
    return (f"Rohstoff: {settings['commodity']}\nMinenstandort: {settings['origin']} ({settings['origin_country']})\n"
            f"Suchbeschreibung (wer kauft den Rohstoff):\n{settings['description']}")


def prepare_workdir(countries: list[dict], settings: dict) -> None:
    shutil.rmtree(WORKDIR, ignore_errors=True)
    (WORKDIR / ".claude").mkdir(parents=True)
    (WORKDIR / "notes").mkdir()
    shutil.copy(ROOT / "search" / "tiers" / "CLAUDE.md", WORKDIR / "CLAUDE.md")
    shutil.copy(ROOT / "search" / "tiers" / "settings.json", WORKDIR / ".claude" / "settings.json")
    (WORKDIR / "notes" / "countries.json").write_text(
        json.dumps([c["country"] for c in countries], ensure_ascii=False, indent=1), encoding="utf-8")


def run_claude(prompt: str, settings: dict, turns: int, timeout_s: int, log_name: str) -> str | None:
    """Startet eine Claude-Session. Gibt eine Fehlermeldung zurück, oder None."""
    args = ["claude", "-p", prompt, "--output-format", "json", "--max-turns", str(turns)]
    if settings.get("model"):
        args += ["--model", settings["model"]]
    env = {k: os.environ[k] for k in ("HOME", "PATH", "LANG", "USER") if k in os.environ}
    env.setdefault("LANG", "C.UTF-8")
    if search_api.ENV.get("ANTHROPIC_API_KEY"):
        env["ANTHROPIC_API_KEY"] = search_api.ENV["ANTHROPIC_API_KEY"]
    # Langlebiger Schlüssel aus `claude setup-token`: läuft nicht nach Tagen ab wie die Anmeldung
    if search_api.ENV.get("CLAUDE_CODE_OAUTH_TOKEN"):
        env["CLAUDE_CODE_OAUTH_TOKEN"] = search_api.ENV["CLAUDE_CODE_OAUTH_TOKEN"]
    try:
        proc = subprocess.run(args, cwd=WORKDIR, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, encoding="utf-8", timeout=timeout_s)
    except subprocess.TimeoutExpired:
        return f"Claude hat das Zeitlimit von {timeout_s // 60} Minuten überschritten."
    (LOG_DIR / f"{log_name}.json").write_text(proc.stdout, encoding="utf-8")
    if METER:
        METER.add_claude(usage.parse_claude_output(proc.stdout))
    (LOG_DIR / f"{log_name}.stderr").write_text(proc.stderr, encoding="utf-8")
    kind = classify_problem(f"{proc.stdout}\n{proc.stderr}") if proc.returncode != 0 else None
    return PROBLEM_MESSAGES[kind] if kind else None


def read_tiers(path: Path, valid: set[str]) -> dict[str, dict]:
    """Liest [{country, tier, reason}] und behält nur gültige Einträge."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return parse_rows(data, valid)


def parse_rows(data, valid: set[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for row in data if isinstance(data, list) else []:
        if not isinstance(row, dict):
            continue
        country, tier, reason = row.get("country"), row.get("tier"), str(row.get("reason") or "").strip()
        if country in valid and isinstance(tier, int) and 1 <= tier <= 5 and reason:
            out[country] = {"tier": tier, "reason": reason[:450]}
    return out


AGY_PROMPT = """Du bewertest Länder für einen Rohstofflieferanten: In welcher Reihenfolge sollen sie nach Kunden durchsucht werden?
Recherchiere mit Websuche und Browser, was du nicht sicher weisst (z. B. ob es im Land passende Abnehmer gibt, eigene Vorkommen, Häfen).

{task}

Bewertungsregeln:
{rules}

Länder (Namen genau so zurückgeben): {countries}

Im Antwortblock: für JEDES genannte Land genau eine Datenzeile:
{{"country": "<Name>", "tier": <1-5>, "reason": "<1-2 Sätze auf Deutsch>"}}"""

REBUTTAL_PROMPT = """Du hast Länder für einen Rohstofflieferanten in Stufen 1-5 eingeteilt. Ein zweiter Prüfer (Claude) kommt bei
den folgenden Ländern auf eine Stufe, die 2 oder mehr von deiner abweicht.

{task}

Bewertungsregeln:
{rules}

Strittige Länder mit deiner und Claudes Einschätzung:
{items}

Regeln für diese Runde: Das ist deine einzige Gelegenheit, darauf einzugehen. Prüfe Claudes Argumente, wo nötig mit einer
Quelle. Ändere deine Stufe nur, wenn seine Argumente stimmen. Sonst bleib dabei und nenne den entscheidenden Grund.

Im Antwortblock: für JEDES dieser Länder genau eine Datenzeile mit deiner endgültigen Position:
{{"country": "<Name>", "tier": <1-5>, "reason": "<1-2 Sätze: warum du bleibst oder änderst>"}}"""


def agy_call(prompt: str, names: list[str], valid: set[str], label: str) -> dict[str, dict]:
    reply = agy_bridge.ask(prompt, timeout_s=15 * 60, label=f"tiers {label}")
    if not reply.ok:
        log(f"   Antigravity {label}: kein Ergebnis ({reply.error})")
        if "Cloud-Umgebungen" in reply.error:  # weitere Pakete hätten dasselbe Problem
            raise RuntimeError(reply.error + " Nichts gespeichert, bitte später nochmals starten.")
        return {}
    rows = parse_rows(reply.rows, valid & set(names))
    log(f"   Antigravity {label}: {len(rows)} von {len(names)} Ländern in {reply.seconds} s")
    return rows


def agy_rate(names: list[str], settings: dict, valid: set[str], label: str) -> dict[str, dict]:
    prompt = AGY_PROMPT.format(task=task_text(settings), rules=rules_text(), countries=", ".join(names))
    return agy_call(prompt, names, valid, label)


def agy_rebut(disputed: list[str], claude: dict, agy: dict, settings: dict, valid: set[str]) -> dict[str, dict]:
    """Runde 1 der strittigen Länder: Antigravity sieht Claudes Sicht und nennt einmal seine endgültige Position."""
    out: dict[str, dict] = {}
    for i in range(0, len(disputed), AGY_BATCH):
        batch = disputed[i:i + AGY_BATCH]
        items = " ".join(f"[{c}: deine Stufe {agy[c]['tier']} ({agy[c]['reason']}); Claude Stufe {claude[c]['tier']} "
                         f"({claude[c]['reason']})]" for c in batch)
        prompt = REBUTTAL_PROMPT.format(task=task_text(settings), rules=rules_text(), items=items)
        out.update(agy_call(prompt, batch, valid, f"Rückfrage {i // AGY_BATCH + 1}"))
    return out


def combine(country: str, c: dict | None, a: dict | None, final: dict | None) -> dict | None:
    """Ein Ergebnis pro Land aus Claude, Antigravity und gegebenenfalls der Abwägung."""
    if c and a and abs(c["tier"] - a["tier"]) <= 1:
        tier = min(c["tier"], a["tier"])
        after = ", nach einer Rückfrage" if a.get("rebuttal") else ""
        reason = (f"Konsens (Claude {c['tier']}, Antigravity {a['tier']}{after}). Claude: {c['reason']} "
                  f"Antigravity: {a['reason']}")
        return {"country": country, "tier": tier, "tier_reason": reason[:1000], "tier_source": "consensus"}
    if c and a and final:
        reason = (f"Strittig (Claude {c['tier']}, Antigravity {a['tier']}), entschieden: {final['reason']} "
                  f"| Claude: {c['reason']} | Antigravity: {a['reason']}")
        return {"country": country, "tier": final["tier"], "tier_reason": reason[:1000], "tier_source": "decided"}
    if c:
        why = "strittig, ohne Abwägung" if a else "von Antigravity nicht bewertet"
        reason = f"Nur Claude ({why}): {c['reason']}" + (f" | Antigravity ({a['tier']}): {a['reason']}" if a else "")
        return {"country": country, "tier": c["tier"], "tier_reason": reason[:1000], "tier_source": "unverified"}
    return None


def main() -> int:
    global LOG_DIR, METER
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    LOG_DIR = ROOT / "logs" / "search" / f"tiers-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    LOG_DIR.mkdir(parents=True, exist_ok=True)

    config = search_api.api("GET", "/config")["settings"]
    info = search_api.api("GET", "/tiers")
    settings = {**info["settings"], "model": config.get("model")}
    os.environ["SEARCH_RESEARCH_MODEL"] = config.get("research_model") or "gemini-4-neon-medium"
    countries = info["to_rate"]
    names = [c["country"] for c in countries]
    valid = set(names)
    if not names:
        progress("Alle Länder haben schon eine Stufe.", "ok")
        return 0
    started = time.time()
    METER = usage.Meter()

    try:
        progress(f"Start: {len(names)} Länder ohne Stufe. Schritt 1 von 4: Claude bewertet.")
        problem = preflight(settings, need_agy=True)
        if problem:
            progress(problem, "failed")
            return 1
        prepare_workdir(countries, settings)
        prompt = (f"Vorschlag. Bewerte alle {len(names)} Länder aus notes/countries.json nach CLAUDE.md.\n\n"
                  f"{task_text(settings)}\n\nVon Hand gesetzte Stufen zur Orientierung (nicht neu bewerten):\n"
                  + json.dumps(info["already_rated"], ensure_ascii=False))
        problem = run_claude(prompt, settings, PROPOSE_TURNS, PROPOSE_TIMEOUT_S, "claude-propose")
        if problem:
            progress(problem, "failed")
            return 1
        claude = read_tiers(WORKDIR / "notes" / "claude.json", valid)
        if len(claude) < len(names) * 0.8:
            progress(f"Claude hat nur {len(claude)} von {len(names)} Ländern bewertet. Abgebrochen, nichts gespeichert.", "failed")
            return 1

        progress(f"Schritt 2 von 4: Antigravity bewertet unabhängig ({len(names)} Länder in Paketen zu {AGY_BATCH}).")
        agy: dict[str, dict] = {}
        batches = [names[i:i + AGY_BATCH] for i in range(0, len(names), AGY_BATCH)]
        # Alle Pakete in derselben Antigravity-Unterhaltung: eine Cloud-Umgebung statt einer pro Paket
        os.environ["AGY_SESSION"] = f"agy-tiers-{os.getpid()}"
        for n, batch in enumerate(batches, 1):
            progress(f"Schritt 2 von 4: Antigravity bewertet unabhängig, Paket {n} von {len(batches)} "
                     f"({len(agy)} Länder bisher).")
            agy.update(agy_rate(batch, settings, valid, f"Paket {n}/{len(batches)}"))
        missing = [c for c in names if c not in agy]
        if missing:  # ein einziger Nachversuch für fehlende Länder
            agy.update(agy_rate(missing, settings, valid, "Nachversuch"))

        if len(agy) < len(names) * 0.8:
            progress(f"Antigravity hat nur {len(agy)} von {len(names)} Ländern bewertet. Ohne Gegenprüfung wird "
                     f"nichts gespeichert. Details in logs/search/ auf dem VPS.", "failed")
            return 1

        def still_disputed() -> list[str]:
            return [c for c in names if c in claude and c in agy and abs(claude[c]["tier"] - agy[c]["tier"]) >= 2]

        disputed = still_disputed()
        progress(f"Schritt 3 von 4: Vergleich. {len(names) - len(disputed)} ohne Streit, {len(disputed)} strittig."
                 + (" Antigravity nimmt einmal Stellung zu Claudes Sicht." if disputed else ""))
        if disputed:
            for c, position in agy_rebut(disputed, claude, agy, settings, valid).items():
                agy[c] = {**position, "rebuttal": True}
            disputed = still_disputed()
            log(f"   Nach der Rückfrage noch strittig: {len(disputed)}")
        final: dict[str, dict] = {}
        if disputed:
            progress(f"Schritt 3 von 4: {len(disputed)} Länder bleiben strittig. Claude entscheidet sie einmal, endgültig.")
            (WORKDIR / "notes" / "disputed.json").write_text(json.dumps(
                [{"country": c, "claude": claude[c], "antigravity": agy[c]} for c in disputed],
                ensure_ascii=False, indent=1), encoding="utf-8")
            problem = run_claude(f"Abwägung. Entscheide die {len(disputed)} strittigen Länder aus notes/disputed.json "
                                 f"nach CLAUDE.md, einmal und endgültig.\n\n{task_text(settings)}",
                                 settings, DECIDE_TURNS, DECIDE_TIMEOUT_S, "claude-decide")
            if problem:
                log(f"WARNUNG Abwägung: {problem}")
            final = read_tiers(WORKDIR / "notes" / "final.json", set(disputed))

        rows = [r for c in names if (r := combine(c, claude.get(c), agy.get(c), final.get(c)))]
        counts = {s: sum(1 for r in rows if r["tier_source"] == s) for s in ("consensus", "decided", "unverified")}
        (LOG_DIR / "result.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        if DRY_RUN:
            log(f"Dry run, nichts gespeichert: {counts}. Ergebnis in {LOG_DIR / 'result.json'}")
            return 0

        progress("Schritt 4 von 4: speichern.")
        written = 0
        for i in range(0, len(rows), 200):
            written += search_api.api("POST", "/tiers", {"rows": rows[i:i + 200]})["written"]
        minutes = int((time.time() - started) / 60)
        progress(f"{written} Länder bewertet in {minutes} Minuten: {counts['consensus']} Konsens, "
                 f"{counts['decided']} strittig und abgewogen, {counts['unverified']} nur von Claude. "
                 f"{len(names) - len(rows)} ohne Ergebnis.", "ok")
        return 0
    except BaseException as err:
        message = str(getattr(err, "code", None) or err) or type(err).__name__
        progress(f"Fehler: {message}"[:4000], "failed")
        return 1
    finally:
        agy_bridge.close()


LOG_DIR = ROOT / "logs" / "search"

if __name__ == "__main__":
    sys.exit(main())

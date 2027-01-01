"""Firmensuche: per Cron alle 2 Minuten. Fragt das CRM, ob ein Suchlauf angefordert
ist, und führt ihn aus.

    python3 scripts/run_search.py            # Normalfall (Cron)
    python3 scripts/run_search.py --dry-run  # nur anzeigen, was anstünde

Ausserdem auf Anforderung: Rohstoff-Profil (profile_proposal.py) und Stufen
vorschlagen (tier_proposal.py, Konsens von Claude und Antigravity).

Ein Suchlauf:
  1. Lauf im CRM anlegen (höchstens „Firmen pro Lauf“ Treffer)
  2. Nächstes Land, das nicht erschöpft ist; für jedes Land eine frische
     Claude-Code-Session nach search/CLAUDE.md (eigene Recherche, Register,
     Antigravity, Eintragen über tools/search_crm.py)
  3. Weiter zum nächsten Land, wenn das Land erschöpft ist und noch Plätze frei sind
  4. Abbruch aus dem CRM beendet die laufende Session sofort
"""

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agy_bridge  # noqa: E402
import search_api  # noqa: E402
import search_sources  # noqa: E402
import usage  # noqa: E402
from run_agent import LAST_QUOTA, PROBLEM_MESSAGES, classify_problem, preflight, quota_check  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOCK = ROOT / ".search.lock"
WORKDIR = Path.home() / ".search-work"
STALE_LOCK_S = 8 * 60 * 60
MAX_COUNTRIES = 6          # so viele Länder höchstens pro Lauf
POLL_S = 15                # so oft wird auf Abbruch geprüft
RESEARCH_LIMIT = "4"       # Antigravity-Rechercheaufträge pro Land
VERIFY_EXTRA = 5           # Gegenprüfungen pro Lauf: Ziel + so viele (für abgelehnte/unsichere)


def log(message: str) -> None:
    print(f"{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')} {message}", flush=True)


def acquire_lock() -> bool:
    try:
        LOCK.mkdir()
        return True
    except FileExistsError:
        if time.time() - LOCK.stat().st_mtime > STALE_LOCK_S:
            shutil.rmtree(LOCK, ignore_errors=True)
            return acquire_lock()
        return False


def prepare_workdir() -> None:
    """Eigener Ordner ausserhalb des Repos, damit die CLAUDE.md des E-Mail-Agents nicht mitgeladen wird."""
    shutil.rmtree(WORKDIR, ignore_errors=True)
    (WORKDIR / ".claude").mkdir(parents=True)
    shutil.copy(ROOT / "search" / "CLAUDE.md", WORKDIR / "CLAUDE.md")
    shutil.copy(ROOT / "search" / "settings.json", WORKDIR / ".claude" / "settings.json")
    (WORKDIR / "tools").symlink_to(ROOT / "scripts")
    (WORKDIR / "notes").mkdir()


def claude_env(run_id: str, settings: dict) -> dict:
    env = {key: os.environ[key] for key in ("HOME", "PATH", "LANG", "USER") if key in os.environ}
    env.setdefault("LANG", "C.UTF-8")
    env.update({
        "SEARCH_RUN_ID": run_id,
        "SEARCH_WORKDIR": str(WORKDIR),
        "SEARCH_RESEARCH_LIMIT": RESEARCH_LIMIT,
        "SEARCH_VERIFY_LIMIT": str(settings["daily_limit"] + VERIFY_EXTRA),
        "SEARCH_RESEARCH_MODEL": settings.get("research_model") or "gemini-4-neon-medium",
        # Alle Antigravity-Aufträge des Laufs in einer Unterhaltung (eine Cloud-Umgebung)
        "AGY_SESSION": f"agy-run-{run_id[:8]}",
    })
    if search_api.ENV.get("ANTHROPIC_API_KEY"):
        env["ANTHROPIC_API_KEY"] = search_api.ENV["ANTHROPIC_API_KEY"]
    # Langlebiger Schlüssel aus `claude setup-token`: läuft nicht nach Tagen ab wie die Anmeldung
    if search_api.ENV.get("CLAUDE_CODE_OAUTH_TOKEN"):
        env["CLAUDE_CODE_OAUTH_TOKEN"] = search_api.ENV["CLAUDE_CODE_OAUTH_TOKEN"]
    return env


def event(run_id: str, kind: str, country: str | None, message: str) -> None:
    try:
        search_api.api("POST", f"/runs/{run_id}/events", {"kind": kind, "country": country, "message": message[:4000]})
    except RuntimeError as err:
        log(f"WARNUNG: Protokolleintrag fehlgeschlagen: {err}")


def run_status(run_id: str) -> dict:
    return search_api.api("GET", f"/runs/{run_id}")


def search_country(run_id: str, country: str, remaining: int, settings: dict, log_dir: Path) -> dict:
    """Eine Claude-Session für ein Land. Gibt das Ergebnis der letzten Zeile zurück, plus 'problem'/'cancelled'."""
    (WORKDIR / ".research_count").unlink(missing_ok=True)  # Recherche pro Land, Gegenprüfungen zählen pro Lauf

    # Vor Claude: Register-Werke und Antigravity als unabhängiger Finder (dieselbe Unterhaltung wie im Lauf)
    os.environ["AGY_SESSION"] = f"agy-run-{run_id[:8]}"
    os.environ["SEARCH_RESEARCH_MODEL"] = settings.get("research_model") or "gemini-4-neon-medium"
    try:
        for message in search_sources.prepare(country, workdir=WORKDIR):
            event(run_id, "info", country, message)
    except Exception as err:  # Quellen sind eine Ergänzung: ohne sie weitersuchen
        event(run_id, "info", country, f"Quellen konnten nicht vorbereitet werden ({type(err).__name__}: {str(err)[:200]}).")
    prompt = (f"Suchlauf {run_id}. Land: {country}. Du darfst in diesem Lauf noch höchstens {remaining} "
              f"Firma(en) eintragen. Arbeite nach CLAUDE.md.")
    args = ["claude", "-p", prompt, "--output-format", "json", "--max-turns", str(settings["max_turns"])]
    if settings.get("model"):
        args += ["--model", settings["model"]]

    safe = "".join(ch if ch.isalnum() else "_" for ch in country)
    stdout_path, stderr_path = log_dir / f"{safe}.json", log_dir / f"{safe}.stderr"
    deadline = time.time() + settings["timeout_minutes"] * 60
    result: dict = {"country": country, "added": 0, "exhausted": False}

    with open(stdout_path, "w", encoding="utf-8") as out, open(stderr_path, "w", encoding="utf-8") as err:
        proc = subprocess.Popen(args, cwd=WORKDIR, env=claude_env(run_id, settings), stdin=subprocess.DEVNULL,
                                stdout=out, stderr=err, text=True, start_new_session=True)
        while proc.poll() is None:
            time.sleep(POLL_S)
            reason = None
            if time.time() > deadline:
                reason = "timeout"
            else:
                try:
                    if run_status(run_id)["cancel_requested"]:
                        reason = "cancelled"
                except RuntimeError as status_err:
                    log(f"WARNUNG: Status nicht abrufbar: {status_err}")
            if reason:
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                result[reason] = True
                break

    text = stdout_path.read_text(encoding="utf-8")
    errors = stderr_path.read_text(encoding="utf-8")
    try:
        output = json.loads(text)
    except ValueError:
        output = {}
    result["num_turns"] = output.get("num_turns")
    result["_output"] = output
    final = (output.get("result") or "").strip().splitlines()
    try:
        line = json.loads(final[-1]) if final else {}
        if isinstance(line, dict):
            result.update({k: line[k] for k in ("added", "exhausted", "note") if k in line})
    except ValueError:
        pass
    if not result.get("cancelled") and (proc.returncode not in (0, None) or output.get("is_error")):
        result["problem"] = classify_problem(f"{text}\n{errors}")
        if "max_turns" in (output.get("subtype") or ""):
            result["note"] = f"Maximale Schritte ({settings['max_turns']}) erreicht."
    return result


def profile_problem() -> str | None:
    """Ohne bestätigtes Rohstoff-Profil wird nicht gesucht (sonst fehlen Register, Antigravity-Liste, Varianten)."""
    status, info = search_api.request("GET", "/profile")
    if status != 200:
        return f"Rohstoff-Profil nicht lesbar (HTTP {status})."
    if not info.get("profile"):
        return "Kein Rohstoff-Profil vorhanden. Im CRM zuerst ein Profil vorschlagen lassen und bestätigen."
    if not info.get("confirmed_at"):
        return "Rohstoff-Profil ist nicht bestätigt. Im CRM prüfen und bestätigen, dann neu starten."
    return None


def report_quota() -> None:
    """Letzten Kontingent-Stand ans CRM (Anzeige oben in der Firmensuche)."""
    if LAST_QUOTA:
        try:
            search_api.api("PATCH", "/quota", {"quota": LAST_QUOTA})
        except RuntimeError as err:
            log(f"WARNUNG: Kontingent nicht gemeldet: {err}")


def do_run(config: dict) -> int:
    settings = config["settings"]
    if not settings["description"].strip():
        log("Keine Suchbeschreibung, Lauf übersprungen.")
        return 0

    run = search_api.api("POST", "/runs", {"trigger": "manual", "target_count": settings["daily_limit"],
                                           "agent_host": socket.gethostname()})
    run_id = run["id"]
    log_dir = ROOT / "logs" / "search" / f"run-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    log_dir.mkdir(parents=True, exist_ok=True)
    log(f"Suchlauf {run_id} gestartet, Ziel {settings['daily_limit']} Firmen")

    summary: list[str] = []
    meter = usage.Meter()
    try:
        problem = profile_problem() or preflight(settings, need_agy=True)
        report_quota()
        if problem:
            search_api.api("PATCH", f"/runs/{run_id}", {"status": "failed", "error": problem})
            log(f"FEHLER: {problem}")
            return 1
        prepare_workdir()

        for _ in range(MAX_COUNTRIES):
            status = run_status(run_id)
            if status["cancel_requested"]:
                break
            if status["remaining"] <= 0:
                break
            if summary:  # vor jedem weiteren Land: reicht das Kontingent noch?
                low = quota_check(need_agy=True)
                report_quota()
                if low:
                    event(run_id, "error", None, low)
                    summary.append(low)
                    search_api.api("PATCH", f"/runs/{run_id}", {"status": "failed", "error": low,
                                                                "summary": (" ".join(summary) + " " + meter.report())[:4000]})
                    log(f"GESTOPPT: {low}")
                    return 1
            fresh = search_api.api("GET", "/config")
            # Ein angefangenes Land zuerst fertig machen, auch wenn sich seine Stufe inzwischen geändert hat
            country = (next((c for c in fresh["countries"] if c["status"] == "in_progress"), None)
                       or next((c for c in fresh["countries"] if c["status"] != "exhausted"), None))
            if not country:
                summary.append("Alle Länder sind erschöpft.")
                break
            name = country["country"]

            search_api.api("PATCH", "/countries", {"country": name, "status": "in_progress"})
            search_api.api("PATCH", f"/runs/{run_id}", {"add_country": name})
            event(run_id, "country_started", name,
                  f"Suche gestartet (Stufe {country['tier'] or '–'}), noch {status['remaining']} Firma(en) frei.")
            log(f"-- {name}, noch {status['remaining']} frei")

            result = search_country(run_id, name, status["remaining"], settings, log_dir)
            meter.add_claude(result.pop("_output", {}))
            # Den Status „erschöpft“ setzt Claude selbst, mit Begründung. Hier nur „durchsucht“ vermerken.
            search_api.api("PATCH", "/countries", {"country": name, "searched": True})
            log(f"   {result}")

            if result.get("cancelled"):
                break
            if result.get("problem"):
                message = PROBLEM_MESSAGES[result["problem"]]
                event(run_id, "error", name, message)
                search_api.api("PATCH", f"/runs/{run_id}", {"status": "failed", "error": message,
                                                            "summary": (" ".join(summary) + " " + meter.report())[:4000]})
                return 1
            if result.get("timeout"):
                event(run_id, "error", name, f"Zeitlimit von {settings['timeout_minutes']} Minuten für das Land erreicht.")
                summary.append(f"{name}: Zeitlimit erreicht.")
                break
            summary.append(f"{name}: {result.get('added', 0)} eingetragen"
                           + (", Land erschöpft." if result.get("exhausted") else "."))
            if not result.get("exhausted"):
                # Land noch nicht fertig, aber die Session hat aufgehört: nächster Lauf macht hier weiter
                if result.get("note"):
                    summary.append(str(result["note"]))
                break

        final = run_status(run_id)
        cancelled = final["cancel_requested"]
        search_api.api("PATCH", f"/runs/{run_id}", {
            "status": "cancelled" if cancelled else "ok",
            "summary": (" ".join(summary) + (" Im CRM abgebrochen." if cancelled else "") + " " + meter.report())[:4000],
        })
        log(f"Suchlauf beendet: {final['found_count']} Firmen{' (abgebrochen)' if cancelled else ''}")
        return 0
    except BaseException as err:
        message = str(getattr(err, "code", None) or err) or type(err).__name__
        log(f"FEHLER: {message}")
        try:
            search_api.api("PATCH", f"/runs/{run_id}", {"status": "failed", "error": message[:4000],
                                                        "summary": (" ".join(summary) + " " + meter.report())[:4000]})
        except Exception as report_err:
            log(f"Konnte den Fehler nicht melden: {report_err}")
        return 1
    finally:
        agy_bridge.close(f"agy-run-{run_id[:8]}")


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    config = search_api.api("GET", "/config")
    if "--dry-run" in sys.argv:
        nxt = next((c["country"] for c in config["countries"] if c["status"] != "exhausted"), None)
        log(f"Dry run: Lauf angefordert={config['run_requested']}, läuft={config['running']}, "
            f"Stufen angefordert={config.get('tiers_requested')}, "
            f"Profil angefordert={config.get('profile_requested')}, "
            f"nächstes Land={nxt}")
        return 0
    if not (config["run_requested"] or config.get("tiers_requested")
            or config.get("profile_requested")):
        return 0  # Normalfall: nichts zu tun, kein Protokoll
    if not acquire_lock():
        log("Ein anderer Suchlauf ist lokal noch aktiv (.search.lock).")
        return 0

    try:
        subprocess.run(["git", "pull", "--ff-only", "-q"], cwd=ROOT, capture_output=True)
        code = 0
        if config.get("profile_requested"):
            log("Rohstoff-Profil angefordert")
            code = subprocess.run([sys.executable, str(ROOT / "scripts" / "profile_proposal.py")], cwd=ROOT).returncode
        if config.get("tiers_requested"):
            log("Stufenvorschlag angefordert")
            code = subprocess.run([sys.executable, str(ROOT / "scripts" / "tier_proposal.py")], cwd=ROOT).returncode or code
        if config["run_requested"]:
            code = do_run(search_api.api("GET", "/config")) or code
        return code
    finally:
        shutil.rmtree(LOCK, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())

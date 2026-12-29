"""Steuerung des Agents über das CRM. Läuft per Cron alle 10 Minuten.

    python3 scripts/run_agent.py           # fragt das CRM, ob ein Lauf fällig ist, und führt ihn aus
    python3 scripts/run_agent.py --force   # Lauf sofort starten (zählt als manuell)
    python3 scripts/run_agent.py --dry-run # nur anzeigen, was passieren würde

Ein Lauf:
  1. Handbook aus dem CRM holen, falls es eine neue Version gibt, umwandeln und prüfen
  2. Queue holen und für jede bereite Firma eine frische Claude-Code-Session starten
  3. Ergebnis jeder Firma und den Abschluss des Laufs ans CRM melden

Was eingestellt ist (Uhrzeit, Pause, Schritte, Zeitlimit, Modell), steht im CRM unter „KI-Agent“.
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import crm  # noqa: E402
import handbook  # noqa: E402
import usage  # noqa: E402

ROOT = crm.ROOT
LOCK = ROOT / ".run.lock"
STATE = ROOT / "handbook" / "state.json"
LOG_KEEP_DAYS = int(crm.ENV.get("LOG_KEEP_DAYS", "30"))
STALE_LOCK_S = 5 * 60 * 60


def log(message: str) -> None:
    print(f"{datetime.now(timezone.utc).strftime('%H:%M:%S')} {message}", flush=True)


def acquire_lock() -> bool:
    try:
        LOCK.mkdir()
        return True
    except FileExistsError:
        if time.time() - LOCK.stat().st_mtime > STALE_LOCK_S:
            shutil.rmtree(LOCK, ignore_errors=True)
            return acquire_lock()
        return False


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def sync_handbook(info: dict | None) -> tuple[str | None, str | None]:
    """Sorgt dafür, dass ein geprüftes Handbook lokal liegt.

    Gibt (Version, Warnung) zurück. Version None heisst: kein brauchbares Handbook.
    """
    state = load_state()
    have_local = handbook.DOCX.exists() and handbook.MD.exists()

    if not info:
        return (state.get("version") if have_local else None), "Im CRM ist kein Handbook aktiv."

    if have_local and state.get("sha256") == info["sha256"]:
        if info["conversion_status"] != "ok":  # z. B. frühere Version wieder aktiviert
            crm.api("PATCH", f"/handbooks/{info['id']}", {"conversion_status": "ok", "version": state.get("version")})
        return state.get("version"), None

    log(f"Neues Handbook im CRM: {info['file_name']}")
    incoming_docx = ROOT / "handbook" / "incoming.docx"
    incoming_md = ROOT / "handbook" / "incoming.md"
    handbook.DOCX.parent.mkdir(exist_ok=True)
    crm.download(info["url"], incoming_docx)

    if handbook.sha256(incoming_docx) != info["sha256"]:
        incoming_docx.unlink(missing_ok=True)
        message = "Die heruntergeladene Datei passt nicht zum Fingerabdruck im CRM."
        crm.api("PATCH", f"/handbooks/{info['id']}", {"conversion_status": "failed", "conversion_error": message})
        return (state.get("version") if have_local else None), message

    try:
        version = handbook.convert(incoming_docx, incoming_md)
    except SystemExit as err:
        incoming_docx.unlink(missing_ok=True)
        incoming_md.unlink(missing_ok=True)
        message = str(err.code)
        crm.api("PATCH", f"/handbooks/{info['id']}", {"conversion_status": "failed", "conversion_error": message})
        fallback = state.get("version") if have_local else None
        note = f" Der Agent arbeitet weiter mit {fallback}." if fallback else ""
        return fallback, f"Neues Handbook nicht übernommen: {message}{note}"

    incoming_docx.replace(handbook.DOCX)
    incoming_md.replace(handbook.MD)
    STATE.write_text(json.dumps({"sha256": info["sha256"], "handbook_id": info["id"], "version": version}), encoding="utf-8")
    crm.api("PATCH", f"/handbooks/{info['id']}", {"conversion_status": "ok", "version": version})
    log(f"Handbook {version} übernommen")
    return version, None


def claude_env(run_id: str | None = None) -> dict:
    # Nur das Nötigste. Das CRM-Token kennt der Agent nicht, das liest crm.py selbst.
    env = {key: os.environ[key] for key in ("HOME", "PATH", "LANG", "USER") if key in os.environ}
    env.setdefault("LANG", "C.UTF-8")
    if run_id:
        env["AGENT_RUN_ID"] = run_id
    if crm.ENV.get("ANTHROPIC_API_KEY"):
        env["ANTHROPIC_API_KEY"] = crm.ENV["ANTHROPIC_API_KEY"]
    # Langlebiger Schlüssel aus `claude setup-token`: läuft nicht nach Tagen ab wie die Anmeldung
    if crm.ENV.get("CLAUDE_CODE_OAUTH_TOKEN"):
        env["CLAUDE_CODE_OAUTH_TOKEN"] = crm.ENV["CLAUDE_CODE_OAUTH_TOKEN"]
    return env


LIMIT_HINTS = ("usage limit", "rate limit", "rate_limit", "limit reached", "quota", "overloaded", " 429")
BILLING_HINTS = ("credit balance", "billing", "payment")
AUTH_HINTS = ("/login", "log in", "logged in", "invalid api key", "authentication", "oauth", "unauthorized", " 401")

PROBLEM_MESSAGES = {
    "limit": "Nutzungslimit von Claude erreicht. Der Lauf wurde abgebrochen, die Firmen kommen beim nächsten Lauf dran.",
    "billing": "Kein Guthaben auf dem Claude-Konto. Bitte in der Claude Console aufladen.",
    "auth": "Claude Code ist auf dem VPS nicht angemeldet. Bitte per SSH als Benutzer agent im Ordner commodity-agent 'claude' starten und neu einloggen.",
}


def classify_problem(text: str) -> str | None:
    """Erkennt Anmelde-, Guthaben- und Limitprobleme an der Ausgabe von Claude Code."""
    low = f" {text.lower()}"
    for kind, hints in (("limit", LIMIT_HINTS), ("billing", BILLING_HINTS), ("auth", AUTH_HINTS)):
        if any(h in low for h in hints):
            return kind
    return None


# Letzter Stand der Kontingente (für die Anzeige im CRM)
LAST_QUOTA: dict = {}


def quota_check(need_agy: bool = False) -> str | None:
    """Stoppt, bevor ein Kontingent ausgeht: Meldung, wenn Claude (oder Antigravity) nur noch ≤ 5 % hat."""
    snapshot, problem = usage.quota_status(claude_env(), need_agy)
    LAST_QUOTA.clear()
    LAST_QUOTA.update(snapshot)
    return problem


def preflight(settings: dict, need_agy: bool = False) -> str | None:
    """Kurzer Test vor dem ersten Lead. Gibt eine Fehlermeldung zurück, oder None wenn alles geht."""
    args = ["claude", "-p", "Antworte nur mit OK", "--max-turns", "1", "--output-format", "json"]
    if settings.get("model"):
        args += ["--model", settings["model"]]
    try:
        # Eigener leerer Ordner, damit nicht CLAUDE.md und das Handbook mitgeladen werden
        with tempfile.TemporaryDirectory() as empty:
            proc = subprocess.run(
                args, cwd=empty, env=claude_env(), stdin=subprocess.DEVNULL,
                capture_output=True, text=True, encoding="utf-8", timeout=180,
            )
    except FileNotFoundError:
        return "Der Befehl 'claude' wurde nicht gefunden. Ist Claude Code auf dem VPS installiert?"
    except subprocess.TimeoutExpired:
        return "Claude Code hat im Test nach 3 Minuten nicht geantwortet."

    try:
        out = json.loads(proc.stdout)
    except ValueError:
        out = {}
    if proc.returncode == 0 and not out.get("is_error"):
        return quota_check(need_agy)
    text = f"{proc.stdout}\n{proc.stderr}"
    kind = classify_problem(text)
    if kind:
        return PROBLEM_MESSAGES[kind]
    detail = (out.get("result") or proc.stderr or proc.stdout or "").strip()[-300:]
    return f"Claude Code funktioniert nicht (Exit-Code {proc.returncode}): {detail}"


def process_company(company: dict, run_id: str, settings: dict, log_dir: Path) -> dict:
    company_id = company["id"]
    work = ROOT / "work" / company_id
    work.mkdir(parents=True, exist_ok=True)

    args = [
        "claude", "-p", f"Bearbeite die Firma {company_id} nach CLAUDE.md. run_id: {run_id}",
        "--output-format", "json", "--max-turns", str(settings["max_turns"]),
    ]
    if settings.get("model"):
        args += ["--model", settings["model"]]

    started = time.time()
    item = {"company_id": company_id, "company_name": company["name"], "result": "error"}
    try:
        proc = subprocess.run(
            args, cwd=ROOT, env=claude_env(run_id), stdin=subprocess.DEVNULL,
            capture_output=True, text=True, encoding="utf-8",
            timeout=settings["timeout_minutes"] * 60,
        )
        (log_dir / f"{company_id}.json").write_text(proc.stdout, encoding="utf-8")
        (log_dir / f"{company_id}.stderr").write_text(proc.stderr, encoding="utf-8")
        try:
            out = json.loads(proc.stdout)
        except ValueError:
            out = {}
        item["num_turns"] = out.get("num_turns")
        item["cost_usd"] = out.get("total_cost_usd")

        final = (out.get("result") or "").strip().splitlines()
        try:
            line = json.loads(final[-1]) if final else {}
        except ValueError:
            line = {}
        if line.get("result") in ("ready", "needs_input", "wrong_fit", "error"):
            item["result"] = line["result"]
            item["draft_id"] = line.get("draft_id") or None
        if item["result"] == "error":
            subtype = out.get("subtype") or ""
            item["problem"] = classify_problem(f"{proc.stdout}\n{proc.stderr}")
            if item["problem"]:
                item["error"] = PROBLEM_MESSAGES[item["problem"]]
            elif "max_turns" in subtype:
                item["error"] = f"Maximale Schritte ({settings['max_turns']}) erreicht, ohne Ergebnis."
            else:
                item["error"] = line.get("reason") or (proc.stderr.strip()[-500:] or f"Exit-Code {proc.returncode}")
    except subprocess.TimeoutExpired:
        item["result"] = "timeout"
        item["error"] = f"Abgebrochen nach {settings['timeout_minutes']} Minuten."
    except FileNotFoundError:
        item["error"] = "Der Befehl 'claude' wurde nicht gefunden. Ist Claude Code installiert und im PATH?"
    finally:
        shutil.rmtree(work, ignore_errors=True)  # Personendaten nicht liegen lassen

    item["duration_seconds"] = int(time.time() - started)
    return item


def cleanup_logs() -> None:
    cutoff = time.time() - LOG_KEEP_DAYS * 86400
    for path in (ROOT / "logs").glob("run-*"):
        if path.is_dir() and path.stat().st_mtime < cutoff:
            shutil.rmtree(path, ignore_errors=True)


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    force, dry_run = "--force" in sys.argv, "--dry-run" in sys.argv

    config = crm.api("GET", "/config")
    if config["running"]:
        log("Laut CRM läuft schon ein Lauf.")
        return 0
    if not (config["due"] or force or dry_run):
        return 0  # Normalfall alle 10 Minuten: nichts zu tun, kein Protokoll
    trigger = config["trigger"] or "manual"

    if dry_run:
        queue = crm.api("GET", "/queue")
        log(f"Dry run: fällig={config['due']} ({config['trigger']}), Handbook im CRM: "
            f"{(config['handbook'] or {}).get('file_name', 'keines')}, lokal: {load_state().get('version', 'keines')}")
        log(f"Queue: {len(queue['ready'])} bereit, {len(queue['waiting'])} wartend, {queue['handled_count']} erledigt")
        for company in queue["ready"]:
            log(f"  würde bearbeiten: {company['name']}")
        return 0

    if not acquire_lock():
        log("Ein anderer Lauf ist lokal noch aktiv (.run.lock).")
        return 0

    run_id = None
    try:
        # Neue Versionen von CLAUDE.md und Skripten holen (gilt ab dem nächsten Lauf voll)
        subprocess.run(["git", "pull", "--ff-only", "-q"], cwd=ROOT, capture_output=True)

        handbook_info = config["handbook"]
        run = crm.api("POST", "/runs", {
            "trigger": trigger,
            "handbook_id": handbook_info["id"] if handbook_info else None,
            "agent_host": socket.gethostname(),
        })
        run_id = run["id"]
        log_dir = ROOT / "logs" / f"run-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
        log_dir.mkdir(parents=True, exist_ok=True)
        log(f"Lauf {run_id} gestartet ({trigger})")

        version, warning = sync_handbook(handbook_info)
        if warning:
            log(f"WARNUNG: {warning}")
        if not version:
            crm.api("PATCH", f"/runs/{run_id}", {"status": "failed", "error": warning or "Kein Handbook vorhanden."})
            return 1
        handbook.check()

        queue = crm.api("GET", "/queue")
        companies = queue["ready"]
        crm.api("PATCH", f"/runs/{run_id}", {
            "status": "running", "handbook_version": version, "companies_total": len(companies), "error": warning,
        })
        log(f"{len(companies)} Firma(en) bereit")

        if companies:
            problem = preflight(config["settings"])
            if problem:
                log(f"FEHLER: {problem}")
                crm.api("PATCH", f"/runs/{run_id}", {"status": "failed", "error": problem})
                return 1

        total_cost = 0.0
        for company in companies:
            log(f"-- {company['name']}")
            item = process_company(company, run_id, config["settings"], log_dir)
            total_cost += float(item.get("cost_usd") or 0)
            log(f"   {item['result']} ({item.get('num_turns')} Schritte, {item.get('cost_usd')} USD)")
            problem = item.pop("problem", None)
            try:
                crm.api("POST", f"/runs/{run_id}/items", {k: v for k, v in item.items() if v is not None})
            except RuntimeError as err:
                log(f"WARNUNG: Ergebnis nicht gemeldet: {err}")
            if problem:
                # Weitere Firmen würden genauso scheitern: abbrechen, sie bleiben in der Queue
                log(f"FEHLER: {PROBLEM_MESSAGES[problem]}")
                crm.api("PATCH", f"/runs/{run_id}", {
                    "status": "failed", "error": PROBLEM_MESSAGES[problem],
                    "total_cost_usd": round(total_cost, 4), "companies_total": len(companies),
                })
                return 1

        crm.api("PATCH", f"/runs/{run_id}", {
            "status": "ok", "handbook_version": version, "companies_total": len(companies),
            "total_cost_usd": round(total_cost, 4), "error": warning,
        })
        log(f"Lauf abgeschlossen, Kosten {total_cost:.2f} USD")
        return 0
    except BaseException as err:  # auch SystemExit aus handbook.check()
        message = str(getattr(err, "code", None) or err) or type(err).__name__
        log(f"FEHLER: {message}")
        if run_id:
            try:
                crm.api("PATCH", f"/runs/{run_id}", {"status": "failed", "error": message[:4000]})
            except Exception as report_err:
                log(f"Konnte den Fehler nicht ans CRM melden: {report_err}")
        return 1
    finally:
        shutil.rmtree(LOCK, ignore_errors=True)
        cleanup_logs()


if __name__ == "__main__":
    sys.exit(main())

"""Verbrauch eines Laufs messen: Antigravity-Kontingent vorher/nachher, Claude-Sitzungen.

Antigravity zeigt nur ganze Prozente. Über mehrere Läufe ergibt sich daraus ein
verlässlicher Durchschnitt pro Firma oder Land. Claude meldet pro Sitzung Schritte,
Tokens und einen API-Gegenwert in USD (bei Abo-Nutzung keine echten Kosten).
"""

import calendar
import json
import os
import re
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AGY = os.path.expanduser("~/.local/bin/agy")


# Unter so viel Rest (Prozent) startet kein neuer Lauf und kein neues Land mehr
MIN_LEFT = 5


def agy_quota() -> dict | None:
    """Verbleibendes Gemini-Kontingent in Prozent: {'five_hour': 98, 'weekly': 99, 'five_hour_reset': '…'}."""
    try:
        proc = subprocess.run([AGY, "usage"], capture_output=True, text=True, encoding="utf-8", timeout=60,
                              env={**os.environ, "AGY_CLI_DISABLE_AUTO_UPDATE": "1"}, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    out: dict = {}
    for line in proc.stdout.splitlines():
        if not line.startswith("Gemini"):
            continue
        match = re.search(r"(\d+)%", line)
        reset = re.search(r"\d{4}-\d\d-\d\dT[\d:]+Z", line)
        key = "five_hour" if "Five Hour" in line else "weekly" if "Weekly" in line else None
        if match and key:
            out[key] = int(match.group(1))
            if reset:
                out[f"{key}_reset"] = reset.group(0)
    return out or None


def claude_quota(env: dict) -> dict | None:
    """Verbleibendes Claude-Abo-Kontingent in Prozent, aus einer Mini-Anfrage (stream-json meldet die Auslastung).

    env: Umgebung für claude (HOME, PATH, CLAUDE_CODE_OAUTH_TOKEN). Kostet einen Bruchteil eines Prozents.
    """
    args = ["claude", "-p", "Antworte nur mit OK", "--output-format", "stream-json", "--verbose", "--max-turns", "1",
            "--model", "haiku"]
    try:
        proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", timeout=120, env=env,
                              cwd=str(Path.home()), stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    for line in proc.stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("type") != "rate_limit_event":
            continue
        windows = (event.get("rate_limit_info") or {}).get("unifiedWindows") or {}
        out: dict = {}
        for key, name in (("five_hour", "five_hour"), ("seven_day", "weekly")):
            w = windows.get(key) or {}
            if isinstance(w.get("utilization"), (int, float)):
                out[name] = max(0, round(100 - w["utilization"] * 100))
                if w.get("resetsAt"):
                    out[f"{name}_reset"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(w["resetsAt"])))
        return out or None
    return None


def _local(iso: str | None) -> str:
    if not iso:
        return "?"
    try:
        stamp = calendar.timegm(time.strptime(iso, "%Y-%m-%dT%H:%M:%SZ"))
        return time.strftime("%d.%m. %H:%M", time.localtime(stamp))
    except ValueError:
        return iso


def quota_status(claude_env: dict | None = None, need_agy: bool = True) -> tuple[dict, str | None]:
    """Stand beider Kontingente und eine Meldung, falls eines unter MIN_LEFT liegt (sonst None)."""
    snapshot = {"checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "min_left": MIN_LEFT,
                "claude": claude_quota(claude_env) if claude_env is not None else None,
                "antigravity": agy_quota() if need_agy else None}
    low = []
    for who, label in (("claude", "Claude"), ("antigravity", "Antigravity")):
        q = snapshot[who] or {}
        for key, window in (("five_hour", "5-Stunden-Fenster"), ("weekly", "Woche")):
            if isinstance(q.get(key), int) and q[key] <= MIN_LEFT:
                low.append(f"{label} {window} nur noch {q[key]} % (erneuert sich am {_local(q.get(key + '_reset'))})")
    snapshot["blocked"] = "; ".join(low) or None
    return snapshot, (f"Kontingent fast aufgebraucht: {snapshot['blocked']}. Gestoppt, bevor es ausgeht." if low else None)


class Meter:
    def __init__(self) -> None:
        self.started = time.time()
        self.quota_before = agy_quota()
        self.claude_sessions = 0
        self.claude_turns = 0
        self.claude_usd = 0.0

    def add_claude(self, output: dict) -> None:
        """Ergebnis-JSON einer Claude-Session (claude -p --output-format json)."""
        if not isinstance(output, dict) or not output:
            return
        self.claude_sessions += 1
        self.claude_turns += int(output.get("num_turns") or 0)
        self.claude_usd += float(output.get("total_cost_usd") or 0)

    def agy_calls(self) -> int:
        """Gespräche mit Antigravity seit Start (der Bote protokolliert jedes als logs/search/agy-*.json)."""
        log_dir = ROOT / "logs" / "search"
        return sum(1 for f in log_dir.glob("agy-*.json") if f.stat().st_mtime >= self.started - 1)

    def report(self) -> str:
        after = agy_quota()
        parts = [f"Antigravity: {self.agy_calls()} Aufträge"]
        if self.quota_before and after:
            parts.append(f"5-Stunden-Fenster {self.quota_before.get('five_hour')} % → {after.get('five_hour')} % übrig, "
                         f"Woche {self.quota_before.get('weekly')} % → {after.get('weekly')} % übrig")
        claude = (f"Claude: {self.claude_sessions} Sitzung(en), {self.claude_turns} Schritte, "
                  f"≈ {self.claude_usd:.2f} USD API-Gegenwert")
        return "Verbrauch: " + ", ".join(parts) + ". " + claude + "."


def parse_claude_output(text: str) -> dict:
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}

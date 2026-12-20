"""Verbrauch eines Laufs messen: Antigravity-Kontingent vorher/nachher, Claude-Sitzungen.

Antigravity zeigt nur ganze Prozente. Über mehrere Läufe ergibt sich daraus ein
verlässlicher Durchschnitt pro Firma oder Land. Claude meldet pro Sitzung Schritte,
Tokens und einen API-Gegenwert in USD (bei Abo-Nutzung keine echten Kosten).
"""

import json
import os
import re
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AGY = os.path.expanduser("~/.local/bin/agy")


def agy_quota() -> dict | None:
    """Verbleibendes Gemini-Kontingent in Prozent: {'five_hour': 98, 'weekly': 99}."""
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
        if match and "Five Hour" in line:
            out["five_hour"] = int(match.group(1))
        elif match and "Weekly" in line:
            out["weekly"] = int(match.group(1))
    return out or None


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

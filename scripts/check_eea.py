"""Daily check whether the EEA industrial register (discodata) is reachable again.

Appends one line per run to logs/eea-check.log. The first time it answers with
data, it also writes data/eea-available.json so the next session notices it.
"""
import json
import pathlib
import urllib.error
import urllib.request
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parent.parent
LOG = ROOT / "logs" / "eea-check.log"
MARKER = ROOT / "data" / "eea-available.json"
URL = (
    "https://discodata.eea.europa.eu/sql?query="
    "SELECT%20TOP%201%20*%20FROM%20%5BIED%5D.%5Blatest%5D.%5BProductionFacility%5D"
    "&p=1&nrOfHits=1"
)


def probe() -> tuple[str, str]:
    req = urllib.request.Request(URL, headers={"User-Agent": "commodity-agent register check"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = resp.read(200_000)
    except urllib.error.HTTPError as e:
        return "down", f"HTTP {e.code}"
    except Exception as e:  # network, timeout
        return "down", type(e).__name__
    try:
        data = json.loads(body)
    except ValueError:
        return "down", "HTTP 200, aber keine Daten (Störungsseite?)"
    if isinstance(data, dict) and data.get("results"):
        return "up", f"HTTP 200, {len(data['results'])} Datensatz"
    return "down", "HTTP 200, leere Antwort"


def main() -> None:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
    state, note = probe()
    LOG.parent.mkdir(exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(f"{now} {'WIEDER DA' if state == 'up' else 'gestört'}: {note}\n")
    if state == "up" and not MARKER.exists():
        MARKER.parent.mkdir(exist_ok=True)
        MARKER.write_text(json.dumps({"first_seen_up": now, "note": note}), encoding="utf-8")


if __name__ == "__main__":
    main()

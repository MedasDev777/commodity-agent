"""Zugang zur Such-API des CRM (/api/agent/search/...). Nur Python-Standardbibliothek.

Die Firmensuche kann ein anderes CRM ansprechen als der E-Mail-Agent, z. B. die
Vercel-Vorschau eines Branches zum Testen. Dafür in .env:

    SEARCH_CRM_URL=https://...vercel.app        # leer = CRM_URL
    VERCEL_PROTECTION_BYPASS=...                # nur nötig für geschützte Vercel-Vorschauen

Das Token wird nie ausgegeben.
"""

import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import crm  # noqa: E402

ENV = crm.ENV
BASE = (ENV.get("SEARCH_CRM_URL") or ENV.get("CRM_URL", "")).rstrip("/") + "/api/agent/search"
TOKEN = ENV.get("AGENT_API_TOKEN", "")
BYPASS = ENV.get("VERCEL_PROTECTION_BYPASS", "")


def request(method: str, path: str, body: dict | None = None, query: dict | None = None) -> tuple[int, dict]:
    if not TOKEN or BASE.startswith("/api"):
        sys.exit("Fehler: CRM_URL/SEARCH_CRM_URL oder AGENT_API_TOKEN fehlt in .env")
    url = BASE + path
    if query:
        url += "?" + urllib.parse.urlencode(query)
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", f"Bearer {TOKEN}")
    if BYPASS:
        req.add_header("x-vercel-protection-bypass", BYPASS)
    if data is not None:
        req.add_header("Content-Type", "application/json; charset=utf-8")
    try:
        with urllib.request.urlopen(req, timeout=90) as res:
            return res.status, json.loads(res.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        try:
            return err.code, json.loads(err.read().decode("utf-8"))
        except ValueError:
            return err.code, {"error": f"http_{err.code}"}


def api(method: str, path: str, body: dict | None = None, query: dict | None = None,
        ok: tuple[int, ...] = (200, 201)) -> dict:
    """Wirft RuntimeError statt das Programm zu beenden."""
    status, data = request(method, path, body, query)
    if status not in ok:
        raise RuntimeError(f"CRM {method} {path}: HTTP {status} {data}")
    return data

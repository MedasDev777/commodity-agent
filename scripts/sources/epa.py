"""US-Emissionsregister (EPA GHGRP, Envirofacts): Anlagen nach Subpart oder NAICS-Code.

Quelle: https://data.epa.gov/efservice (öffentlich, ohne Anmeldung). Erfasst Anlagen ab
25 000 t CO2e pro Jahr bzw. bestimmter Branchen (z. B. Subpart N Glas, S Kalk, H Zement, Q Stahl).
"""

import json
import time
import urllib.request

from . import Candidate

BASE = "https://data.epa.gov/efservice"
EVIDENCE = "https://ghgdata.epa.gov/ghgp/main.do"
COVERED_COUNTRIES = ["USA"]


def _get(path: str):
    request = urllib.request.Request(f"{BASE}/{path}/JSON", headers={"User-Agent": "Mozilla/5.0 (data import)"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=180) as response:
                return json.loads(response.read())
        except (OSError, ValueError):
            if attempt == 2:
                raise
            time.sleep(5)


def subparts() -> dict[str, str]:
    """Amtliche Liste der Subparts: Buchstabe -> Branche."""
    return {r["subpart_name"]: r.get("subpart_category") or "" for r in _get("PUB_DIM_SUBPART")}


def latest_year() -> int:
    year = time.gmtime().tm_year
    for y in range(year, year - 5, -1):
        if _get(f"PUB_DIM_FACILITY/year/{y}/ROWS/0:0"):
            return y
    raise RuntimeError("EPA: kein Berichtsjahr gefunden")


def facilities(subpart_names: list[str] = (), naics: list[str] = ()) -> list[Candidate]:
    year = latest_year()
    ids = {r["subpart_name"]: r["subpart_id"] for r in _get("PUB_DIM_SUBPART")}
    rows: dict[int, dict] = {}
    for name in subpart_names:
        if name in ids:
            for r in _get(f"PUB_DIM_FACILITY/year/{year}/PUB_FACTS_SUBP_GHG_EMISSION/sub_part_id/{ids[name]}"):
                rows.setdefault(r["facility_id"], r)
    for code in naics:
        for r in _get(f"PUB_DIM_FACILITY/year/{year}/naics_code/{code}"):
            rows.setdefault(r["facility_id"], r)
    out = []
    for fid, r in rows.items():
        out.append(Candidate(
            source="epa", source_id=str(fid), name=r["facility_name"],
            company=(r.get("parent_company") or r["facility_name"]).split(" (")[0],
            country="USA", city=(r.get("city") or "").title(),
            address=f"{r.get('address1') or ''}, {r.get('state') or ''} {r.get('zip') or ''}".strip(", "),
            activity=r.get("reported_industry_types") or "", active=True,
            warning="" , evidence_url=f"https://ghgdata.epa.gov/ghgp/service/facilityDetail/{year}?id={fid}&ds=E&et=&popup=true",
        ))
    return out

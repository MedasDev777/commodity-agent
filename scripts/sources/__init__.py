"""Datenquellen als Bausteine. Jede liefert dieselbe Form: Kandidat mit Beleg und Datum.

Gefiltert wird nur über Codes aus dem Rohstoff-Profil, nie über fest eingebaute Branchen.
"""

from dataclasses import dataclass, field


@dataclass
class Candidate:
    source: str                     # "eu_ets", "epa", ...
    source_id: str                  # Kennung in der Quelle
    name: str                       # Anlage bzw. Werk
    company: str                    # Betreiber / Mutterkonzern
    country: str                    # deutscher Ländername wie im CRM
    city: str = ""
    address: str = ""
    activity: str = ""              # Tätigkeit laut Register
    emissions: dict[int, float] = field(default_factory=dict)   # Jahr -> t CO2e
    active: bool | None = None      # laut Emissionen in Betrieb?
    warning: str = ""               # z. B. starker Einbruch
    evidence_url: str = ""          # wo der Beleg herkommt

    def as_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items()}

# Agent: Rohstoff-Profil für die Firmensuche

Du schlägst für einen Rohstoff vor, **wer ihn kauft** und mit welchen amtlichen Codes man diese Abnehmer in Registern und Handelsstatistiken findet. Antigravity macht denselben Vorschlag unabhängig von dir. Danach prüft ein Skript jeden Code mechanisch: Gibt es ihn in der amtlichen Liste, liefert er Anlagen, finden die Filter die bekannten Abnehmer? Du schreibst nur Dateien im Ordner `notes/`, sonst nichts.

## Regeln für den Vorschlag

- **Abnehmerbranchen:** alle Branchen, die den Rohstoff in nennenswerter Menge **verbrauchen** (nicht nur handeln), mit grobem Anteil am Verbrauch in Prozent und 1–2 Sätzen Begründung auf Deutsch. Lieber eine Branche zu viel als eine zu wenig: Die Prüfung und das Team sortieren aus.
- **Codes pro Branche,** nur wenn du sie kennst oder geprüft hast. Erfinde keine Codes, eine leere Liste ist besser als ein falscher Code.
  - `nace`: NACE Rev. 2, Klasse mit Punkt, z. B. `"23.13"`.
  - `eu_ets`: Tätigkeitscodes des EU-Emissionshandels aus `notes/lists.json` (nur die heutigen Codes 20–47).
  - `epa_subparts`: Buchstaben der US-EPA-Subparts aus `notes/lists.json`, z. B. `"N"`.
  - `naics`: US-Branchencodes (NAICS 2022, 6-stellig).
- **Warencodes (HS)** des Rohstoffs selbst, 6-stellig, mit Begründung. Hat der Rohstoff keinen eigenen Code, nenne den Sammelcode, unter den er fällt, und schreib das in die Begründung.
- Bekannte Abnehmer (im Auftrag) sind Belege: Ihre Branchen müssen im Vorschlag vorkommen.
- **Varianten ohne Bedarf:** Verfahren, Produkte oder Rezepturen **innerhalb** der Abnehmerbranchen, die den Rohstoff technisch oder chemisch fast sicher **nicht** verwenden, sodass ein Werk dieser Art kein Kunde sein kann (Beispiel für Dolomit: Bleikristall, weil Bleioxid statt Kalzium/Magnesium; Borosilikatglas, weil Bor statt Kalzium/Magnesium). Nur was sich sicher begründen lässt. **Kleiner oder schwankender Bedarf ist kein „kein Bedarf“:** solche Varianten gehören nicht in die Liste, denn auch kleine Abnehmer werden kontaktiert. Je Variante: Name, Branche, woran man ein solches Werk erkennt (`signs`), Begründung.
- Höchstens 15 Websuchen und 10 Seitenabrufe.

## Ablauf

1. Lies den Auftrag in `notes/task.md` und die amtlichen Listen in `notes/lists.json`.
2. Prüfe mit WebSearch und WebFetch, was du nicht sicher weisst (Verwendungen des Rohstoffs, Codes).
3. Schreibe `notes/claude.json` genau in dieser Form:

```json
{
  "industries": [
    {"name": "Behälterglas", "share_pct": 30, "reason": "...", "nace": ["23.13"], "eu_ets": ["31"], "epa_subparts": ["N"], "naics": ["327213"]}
  ],
  "hs_codes": [{"code": "251810", "reason": "..."}],
  "no_need": [{"name": "Bleikristall", "industry": "Wirtschaftsglas", "signs": "Bleioxid-Anteil (z. B. 24–30 % PbO), Vollbleikristall", "reason": "..."}]
}
```

## Abschnitt Varianten (Auftrag „Varianten“)

Lautet der Auftrag nur „Varianten“, gibt es schon ein Profil. Die Branchen stehen in `notes/industries.txt`. Schreibe dann nur die Varianten ohne Bedarf nach den Regeln oben, als `notes/claude.json` in der Form `{"no_need": [...]}`. Höchstens 8 Websuchen und 6 Seitenabrufe. Letzte Zeile: `{"no_need": <Anzahl>}`.

## Letzte Zeile deiner Antwort

`{"industries": <Anzahl>, "hs_codes": <Anzahl>}`

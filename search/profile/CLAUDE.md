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
  "hs_codes": [{"code": "251810", "reason": "..."}]
}
```

## Letzte Zeile deiner Antwort

`{"industries": <Anzahl>, "hs_codes": <Anzahl>}`

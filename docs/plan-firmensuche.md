# Plan Firmensuche (Mechanismus 1), Stand 21.12.2026

Ziel: präzise, belegte Abnehmerlisten für **jeden** Rohstoff, nicht auf Dolomit/Glas zugeschnitten.
Grundsätze: amtliche Daten zuerst, KI danach. Wer findet, prüft nicht selbst. Alles mit Beleg und Datum.
Kein Hin und Her zwischen den Agenten: feste Antwortformen, begrenzte Runden, mechanische Prüfungen entscheiden.

CRM-Änderungen nur auf Branch `feat/company-search` (User mergt, führt Migrationen aus). Agent-Repo direkt auf main.

## Erledigt
- Clay am 29.12.2026 komplett entfernt (User-Entscheid: Trial-Grenze 50 Treffer, zu ungenau). Quellen jetzt: eigene Recherche, Register, Antigravity
- Statusanzeige für VPS-Aufträge (Stufen, Profil)
- Kontingent-Wächter: Stopp bei ≤ 5 % Rest (Claude und Antigravity), Anzeige im CRM
- Antigravity-Länderliste 30 Tage wiederverwendet
- Antigravity-Brücke: Hinweisfenster, Einfügen in einem Stück, eine Unterhaltung pro Lauf (AGY_SESSION), Grenze 5 Cloud-Umgebungen
- Stufen aller 198 Länder im Konsens (195 Konsens, 3 abgewogen)

## A. Rohstoff-Profil (macht alles rohstoffunabhängig)
1. Einstellungen pro CRM: Rohstoff, Qualität, Ursprung, Warencodes (HS), Abnehmerbranchen mit Branchencodes (NACE), Register-Tätigkeiten (EU ETS, EPA Subparts/NAICS), bekannte Abnehmer
2. Vorschlag Claude und Antigravity unabhängig, nach festen Regeln
3. Mechanische Prüfung (Skript): Codes existieren in amtlichen Listen; Probeabfragen liefern sinnvolle Mengen; bekannte Abnehmer und CRM-Firmen werden von den Filtern gefunden (Trefferquote)
4. Was nur ein Agent vorschlägt, entscheidet die Prüfung, sonst "strittig" für den User. Keine Diskussionsrunden
5. User bestätigt im CRM; erst dann Stufen und Suche
6. Später: Ergänzungsvorschläge aus den Funden ("Branche X fehlt")

## B. Datenquellen als Bausteine (Kandidat, Beleg, Datum)
1. EU-Emissionshandel: union-registry-data.ec.europa.eu/api/data-download (operators_daily.csv.gz, verified_emissions_YYYY_en.xlsx). Aktiv = Emissionen im letzten gemeldeten Jahr, starker Einbruch = Warnsignal
2. US-Register EPA GHGRP (Envirofacts): nach Subpart bzw. NAICS
3. EU-Industrieregister EEA (NACE): **offen, nicht vergessen.** Seit mindestens 21.12.2026 gestört ("Temporary disruption", HTTP 503), am 28.12. weiterhin. Bei jeder Arbeit an der Firmensuche neu prüfen: `curl -s -o /dev/null -w "%{http_code}" "https://discodata.eea.europa.eu/sql?query=SELECT%20TOP%201%20*%20FROM%20%5BIED%5D.%5Blatest%5D.%5BProductionFacility%5D"` (200 = wieder da). Ergänzt EU ETS um kleinere Anlagen und Branchen ohne Emissionshandel
4. UN Comtrade (nur Stufen): braucht Gratis-Schlüssel COMTRADE_API_KEY in der VPS-.env (User trägt selbst ein)
5. KI-Recherche (siehe D)

## C. Stufen neu berechnet
Optional (heutige Stufen sind im Konsens). Angefangene Länder werden immer zuerst fertig bearbeitet, auch wenn sich ihre Stufe ändert. Punktzahl aus Importmenge (Comtrade), Zahl aktiver Abnehmerwerke (Register), Seeweg ab Ursprung, Sanktionen. Agenten schreiben Begründung, prüfen nur Ausreisser. Von Hand gesetzte Stufen bleiben.

## D. Suchlauf neu, pro Land
1. Register-Kandidaten (wo erfasst): amtlicher Beleg = Schmelznachweis; Claude prüft Zuordnung, Website, Doppelte
2. Claude sucht zuerst selbst, notiert Funde (Unabhängigkeit)
3. Antigravity als Finder: alle Werke mit wörtlichem Zitat + Nachweis laufender Betrieb (<= ~2 Jahre), feste Form, 1–2 Aufträge pro Land
4. Skript prüft Zitate mechanisch (Seite laden, Satz vorhanden?); sonst Claude; sonst höchstens "unsicher"
5. Über Kreuz: Antigravity-Funde prüft Claude, nur-Claude-Funde prüft Antigravity
6. Streit: eine Rückfrage an Antigravity, dann Claude entscheidet oder "unsicher"
7. Eintrag mit Belegen und "gefunden von" (mehrfach möglich)

## E. Statistik und Rückmeldung
1. found_by erweitern: Register, Claude, Antigravity (erledigt)
   - E2/E3 gebaut 01.01.2027 (CRM fea7186, Migration 20270101000000_search_feedback.sql): Bewertung auf der Firmenseite, Karte „Qualität der Funde“ auf der Seite Firmensuche
2. Bewertung "stimmt / falsch" im CRM
3. Auswertung pro Quelle: Funde, Fehlerquote, nur-hier-gefunden

## F. Später
- Gemeinsames Antigravity-Budget/Priorität/Gleichzeitigkeit (5 Umgebungen, 5-Stunden-Fenster) für E-Mail-Agent, Personensuche, 2–3 CRMs
  - Messwert 29.12.2026: ein Land mit Antigravity als Finder ≈ 5–6 % des 5-Stunden-Fensters, ≈ 1,5 % der Woche (Claude ≈ 2 % Fenster pro Land). Antigravity ist der Engpass.
  - Option zweites Antigravity-Konto: getrennte Konfigurationsordner, Auswahl nach Restkontingent (usage.agy_quota), Verbrauch pro Konto; verdoppelt auch die 5 Umgebungen. Vorher klärt der User Googles Nutzungsbedingungen (Mehrfachkonten zur Umgehung von Limits evtl. verboten); Alternative höherer Plan oder ein Konto pro CRM.
- Weitere Länderregister
- **Werke und Gruppen zusammenführen (User-Hinweis 01.01.2027):** Die Suche trägt jedes Werk einzeln ein ("Firma - Ort"), auch mehrere Werke eines Konzerns im selben Land. Ob Werke später zusammengelegt werden, hängt von der Hierarchie im Unternehmen ab und zeigt sich spätestens bei der **Kontaktpersonen-Suche** (geplanter eigener KI-Prozess im CRM): Betreut eine Person vermutlich mehrere Werke (zentraler Einkauf/Procurement o. Ä.), kann man die Werke nachträglich zusammenlegen oder einer Gruppe zuordnen. Dabei beachten: Der E-Mail-Agent sieht den Mailverlauf nur pro Firma. Ohne Verknüpfung Werk ↔ Gruppe erkennt er keinen Zweitkontakt (Handbook 8.10), wenn die Gruppe schon angeschrieben wurde (Beispiel: "MEG" Kontaktiert, dazu 3 neue MEG-Werke). Im Testbetrieb bewusst ignoriert, vor Prod-Betrieb klären.
- Werke im Bau: werden seit 01.01.2027 eingetragen und im CRM als "IM BAU: Stand, geplanter Start" markiert (Lieferanten werden vor dem Start gewählt)

## Reihenfolge
A -> B1/B2 -> E1 -> D -> C -> E2/E3 -> B3 -> F

## Offen beim User
- ~~Migration 20261229020000_remove_clay.sql ausführen~~ (erledigt 01.01.2027)
- Sanktionsländer (Russland, Belarus, Iran) festlegen
- ~~PR fix/unknown-status-fallback mergen~~ (gemergt als PR #5)
- Nach Merge: SEARCH_CRM_URL und VERCEL_PROTECTION_BYPASS aus VPS-.env entfernen

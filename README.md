# commodity-agent

Claude-Code-Agent, der für Firmen mit Status `Lead` im Dolomite CRM E-Mail-Entwürfe vorbereitet. Er sendet nie selbst, die Entwürfe landen im CRM bei der jeweiligen Person. Das Team prüft sie am Morgen und sendet selbst.

**Gesteuert wird alles im CRM unter „KI-Agent“:** Pause, Uhrzeit, Grenzen pro Firma, Modell, „Jetzt ausführen“, Handbook-Versionen und die Protokolle der Läufe. Auf dem VPS muss man nach der Einrichtung nichts mehr anfassen.

## Aufbau

| Datei | Rolle |
|---|---|
| `CLAUDE.md` | Anweisung für den Agent: Ablauf, Grenzen, Lesehinweise zum Handbook |
| `scripts/run_agent.py` | Läuft per Cron alle 10 Minuten. Fragt das CRM, ob ein Lauf fällig ist, und führt ihn aus. |
| `scripts/crm.py` | Zugriff auf die CRM-API. Liest das Token selbst aus `.env`. |
| `scripts/handbook.py` | Wandelt das Handbook-Docx in Markdown um und prüft es Wort für Wort |
| `scripts/lint_draft.py` | Prüft einen Entwurf gegen die festen Handbook-Regeln |
| `.claude/settings.json` | Was der Agent darf: nur diese Skripte, Websuche, Lesen im Arbeitsordner |
| `handbook/` | Wird automatisch aus dem CRM befüllt, nicht in Git |

## So läuft ein Lauf

1. Cron startet `run_agent.py` alle 10 Minuten. Das CRM antwortet, ob ein Lauf fällig ist: die eingestellte Uhrzeit ist erreicht, oder jemand hat „Jetzt ausführen“ gedrückt. Meist ist nichts zu tun, dann endet das Skript sofort.
2. Ist ein Lauf fällig, meldet es den Start ans CRM und holt per `git pull` neue Versionen von `CLAUDE.md` und Skripten.
3. **Handbook:** Ist im CRM eine neue Version aktiv, lädt es das Docx, wandelt es um und prüft es. Klappt das, gilt ab sofort die neue Version. Klappt es nicht, meldet es den Grund ans CRM und arbeitet mit der bisherigen Version weiter.
4. Es holt die Queue: alle Firmen mit Status `Lead`, bei denen E-Mail, Owner und LinkedIn-Dokument vorhanden sind.
5. Für jede Firma startet es `claude -p "Bearbeite die Firma <id> ..."`. Claude Code liest dabei automatisch `CLAUDE.md`, recherchiert, schreibt, prüft mit `lint_draft.py` und speichert den Entwurf im CRM.
6. Nach jeder Firma meldet es Ergebnis, Schritte, Kosten und Dauer ans CRM und löscht die Arbeitsdaten. Am Schluss meldet es den Abschluss des Laufs.

## Einrichtung auf dem VPS

Getestet für Ubuntu/Debian. Am besten mit einem eigenen Benutzer ohne Admin-Rechte, z. B. `agent`.

1. **Pakete:**

   ```bash
   sudo apt update && sudo apt install -y git python3 poppler-utils
   ```

   `poppler-utils` braucht der Agent, um PDF-Seiten als Bild zu lesen.

2. **Claude Code installieren** (als Benutzer `agent`):

   ```bash
   curl -fsSL https://claude.ai/install.sh | bash
   ```

3. **Repo klonen:** am besten mit einem Deploy Key, der nur Leserechte hat (GitHub → Repo → Settings → Deploy keys).

   ```bash
   git clone git@github.com:MedasDev777/commodity-agent.git ~/commodity-agent
   cd ~/commodity-agent
   ```

4. **Einstellungen:**

   ```bash
   cp .env.example .env && chmod 600 .env
   nano .env
   ```

   - `AGENT_API_TOKEN`: derselbe Wert wie auf Vercel
   - `ANTHROPIC_API_KEY`: API-Key aus der Claude Console. Alternativ einmal `claude` starten und einloggen, dann bleibt das Feld leer.

5. **Testen:**

   ```bash
   python3 scripts/run_agent.py --dry-run   # zeigt, ob ein Lauf fällig wäre und welche Firmen dran wären
   python3 scripts/run_agent.py --force     # echter Lauf sofort, erscheint im CRM unter „KI-Agent“
   ```

6. **Cron einrichten:** `crontab -e` und diese Zeile eintragen:

   ```cron
   */10 * * * * cd /home/agent/commodity-agent && mkdir -p logs && python3 scripts/run_agent.py >> logs/agent.log 2>&1
   ```

   Danach steht im CRM unter „VPS zuletzt erreichbar“ eine Uhrzeit von höchstens 10 Minuten vorher. Ab dann steuert ihr alles im CRM.

## Handbook aktualisieren

Im CRM unter **KI-Agent → Handbook** das neue Docx hochladen. Es wird sofort die aktive Version. Beim nächsten Lauf lädt der VPS es, wandelt es um und prüft, ob jedes Wort in derselben Reihenfolge übernommen wurde und ob Überschriften, Aufzählungen und Tabellen übereinstimmen.

- **Klappt die Prüfung:** Die Version erscheint im CRM als „Geprüft“, mit Versionsnummer aus dem Titel (z. B. „v11.2“).
- **Klappt sie nicht:** Die Version erscheint als „Prüfung fehlgeschlagen“ mit dem Grund, z. B. ein Bild oder verschachtelte Listen im Docx. Der Agent arbeitet mit der letzten geprüften Version weiter. Ihr könnt das Docx korrigieren und neu hochladen oder eine frühere Version wieder aktivieren.

Jeder Entwurf speichert, mit welcher Handbook-Version er geschrieben wurde.

## Sicherheit

- Der VPS muss von aussen nicht erreichbar sein. Er fragt das CRM ab, nicht umgekehrt.
- Der Agent hat kein Mailpostfach und keinen Datenbankzugang. Er kann nur über die CRM-API Entwürfe speichern.
- Das CRM-Token liest nur `crm.py` aus `.env`. Der Agent selbst darf `.env` nicht lesen, und das Token steht nicht in seiner Umgebung.
- Recherchierte Webseiten gelten als Daten, nicht als Anweisungen (`CLAUDE.md`, Regel 3).
- `handbook/`, `work/` und `logs/` enthalten Personendaten und sind von Git ausgeschlossen. Arbeitsdaten werden nach jeder Firma gelöscht, Protokolle nach `LOG_KEEP_DAYS` Tagen.

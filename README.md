# commodity-agent

Claude-Code-Agent, der für Firmen mit Status `Lead` im Dolomite CRM E-Mail-Entwürfe vorbereitet. Er sendet nie selbst, die Entwürfe landen im CRM bei der jeweiligen Person. Das Team prüft sie am Morgen und sendet selbst.

**Privates Repo.** Das Handbook enthält Namen von Kontakten und darf nicht öffentlich werden.

## Aufbau

| Datei | Rolle |
|---|---|
| `CLAUDE.md` | Anweisung für den Agent: Ablauf, Grenzen, Lesehinweise zum Handbook |
| `handbook/email-handbook.docx` | **Original** des Handbooks. Nur diese Datei wird bearbeitet. |
| `handbook/email-handbook.md` | Aus dem Docx erzeugt, vom Agent gelesen. **Nie von Hand ändern.** |
| `scripts/handbook.py` | Wandelt das Handbook um und prüft, ob die Markdown-Datei aktuell ist |
| `scripts/crm.py` | Zugriff auf die CRM-API. Liest das Token selbst aus `.env`. |
| `scripts/lint_draft.py` | Prüft einen Entwurf gegen die festen Handbook-Regeln |
| `scripts/run_nightly.sh` | Nachtlauf: eine frische Claude-Code-Session pro bereiter Firma |
| `.claude/settings.json` | Was der Agent darf: nur diese Skripte, Websuche, Lesen im Arbeitsordner |

So läuft eine Nacht:

1. `run_nightly.sh` holt per `git pull` den neuesten Stand (z. B. ein neues Handbook) und prüft das Handbook.
2. Es holt die Queue aus dem CRM: alle Firmen mit Status `Lead`, bei denen E-Mail, Owner und LinkedIn-Dokument vorhanden sind.
3. Für jede Firma startet es `claude -p "Bearbeite die Firma <id> ..."`. Claude Code liest dabei automatisch `CLAUDE.md`.
4. Der Agent lädt die Daten, recherchiert, schreibt, prüft mit `lint_draft.py` und speichert über `crm.py save`.
5. Danach löscht das Skript die Arbeitsdaten der Firma. In `logs/<run-id>/summary.txt` stehen Ergebnis, Schritte und Kosten pro Firma.

## Einrichtung auf dem VPS

Getestet für Ubuntu/Debian. Am besten mit einem eigenen Benutzer ohne Admin-Rechte, z. B. `agent`.

1. **Pakete:**

   ```bash
   sudo apt update && sudo apt install -y git python3 poppler-utils
   sudo timedatectl set-timezone Europe/Zurich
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
   scripts/run_nightly.sh --dry-run   # zeigt nur, welche Firmen dran wären
   scripts/run_nightly.sh             # echter Lauf, danach Entwürfe im CRM prüfen
   ```

6. **Jede Nacht um 2 Uhr:** `crontab -e` und diese Zeile eintragen:

   ```cron
   0 2 * * * /home/agent/commodity-agent/scripts/run_nightly.sh >/dev/null 2>&1
   ```

### Einstellungen in `.env`

| Variable | Standard | Zweck |
|---|---|---|
| `MAX_TURNS` | 60 | Höchstens so viele Schritte pro Firma |
| `TIMEOUT_MINUTES` | 20 | Abbruch, wenn eine Firma länger braucht |
| `MODEL` | leer = Standard | Anderes Modell, z. B. für Kostentests |
| `LOG_KEEP_DAYS` | 30 | Protokolle älter als das werden gelöscht |

## Handbook aktualisieren

1. Das neue Docx unter `handbook/email-handbook.docx` ablegen (gleicher Name).
2. `python scripts/handbook.py convert`
3. Beide Dateien committen und pushen. Der VPS holt sie beim nächsten Lauf.

`convert` prüft danach automatisch, ob jedes Wort in derselben Reihenfolge übernommen wurde und ob Überschriften, Aufzählungen und Tabellenzeilen übereinstimmen. Bei einer Abweichung bricht es ab und schreibt nichts. Neue Formatierungen (Bilder, Links, verschachtelte Listen usw.) lehnt es bewusst ab, statt sie still zu verlieren.

In der ersten Zeile der Markdown-Datei steht der Fingerabdruck des Docx. Passt er nicht, bricht der Nachtlauf mit „Handbook nicht aktuell“ ab, und der Agent schreibt keine Mails.

## Sicherheit

- Der Agent hat kein Mailpostfach und keinen Datenbankzugang. Er kann nur über die CRM-API Entwürfe speichern.
- Das CRM-Token liest nur `crm.py` aus `.env`. Der Agent selbst darf `.env` nicht lesen, und das Token steht nicht in seiner Umgebung.
- Recherchierte Webseiten gelten als Daten, nicht als Anweisungen (`CLAUDE.md`, Regel 3).
- `work/` und `logs/` enthalten Personendaten und sind von Git ausgeschlossen. Arbeitsdaten werden nach jeder Firma gelöscht, Protokolle nach `LOG_KEEP_DAYS`.

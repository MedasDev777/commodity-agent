#!/usr/bin/env bash
# Nachtlauf: bearbeitet alle bereiten Lead-Firmen, je Firma eine frische Claude-Code-Session.
#
#   scripts/run_nightly.sh            # normaler Lauf
#   scripts/run_nightly.sh --dry-run  # nur anzeigen, welche Firmen bearbeitet würden
#
# Einstellungen in .env (siehe .env.example). Ergebnisse unter logs/<run-id>/.
set -uo pipefail

cd "$(dirname "$0")/.."
ROOT="$(pwd)"

DRY_RUN=0
[ "${1:-}" = "--dry-run" ] && DRY_RUN=1

env_value() { grep -E "^$1=" .env 2>/dev/null | tail -1 | cut -d= -f2- | sed -e 's/^["'\'']//' -e 's/["'\'']$//'; }
MAX_TURNS="$(env_value MAX_TURNS)";            MAX_TURNS="${MAX_TURNS:-60}"
TIMEOUT_MIN="$(env_value TIMEOUT_MINUTES)";    TIMEOUT_MIN="${TIMEOUT_MIN:-20}"
MODEL="$(env_value MODEL)"
API_KEY="$(env_value ANTHROPIC_API_KEY)"
LOG_KEEP_DAYS="$(env_value LOG_KEEP_DAYS)";    LOG_KEEP_DAYS="${LOG_KEEP_DAYS:-30}"

RUN_ID="run-$(date -u +%Y%m%dT%H%M%SZ)"
LOG_DIR="logs/$RUN_ID"
mkdir -p "$LOG_DIR" work

# Nur ein Lauf gleichzeitig
if ! mkdir .run.lock 2>/dev/null; then
  echo "Ein anderer Lauf ist noch aktiv (.run.lock). Abbruch."
  exit 0
fi
trap 'rmdir "$ROOT/.run.lock" 2>/dev/null' EXIT

exec > >(tee -a "$LOG_DIR/run.log") 2>&1
echo "== $RUN_ID gestartet $(date -u +%FT%TZ)"

# Neue Handbook-Version holen, falls per Git aktualisiert
git pull --ff-only -q 2>/dev/null || echo "WARNUNG: git pull fehlgeschlagen, arbeite mit lokalem Stand."

if ! python3 scripts/handbook.py check; then
  echo "ABBRUCH: Handbook nicht aktuell. Bitte scripts/handbook.py convert ausführen und committen."
  exit 1
fi

if ! python3 scripts/crm.py queue > "$LOG_DIR/queue.json"; then
  echo "ABBRUCH: Queue konnte nicht geladen werden."
  exit 1
fi

mapfile -t IDS < <(python3 - "$LOG_DIR/queue.json" <<'PY'
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
for company in data["ready"]:
    print(company["id"])
print(f"Queue: {len(data['ready'])} bereit, {len(data['waiting'])} wartend, {data['handled_count']} erledigt", file=sys.stderr)
for company in data["waiting"]:
    missing = sorted({m for p in company["people"] for m in p["missing"]}) or ["keine Personen"]
    print(f"  wartet: {company['name']} ({', '.join(missing)})", file=sys.stderr)
PY
)

if [ "$DRY_RUN" = 1 ]; then
  echo "Dry run: ${#IDS[@]} Firma(en) würden bearbeitet: ${IDS[*]:-keine}"
  exit 0
fi

CLAUDE_ARGS=(--output-format json --max-turns "$MAX_TURNS")
[ -n "$MODEL" ] && CLAUDE_ARGS+=(--model "$MODEL")

# Der Agent bekommt nur, was er braucht: kein CRM-Token in der Umgebung, das liest nur crm.py aus .env
CLAUDE_ENV=(HOME="$HOME" PATH="$PATH" LANG="${LANG:-C.UTF-8}")
[ -n "$API_KEY" ] && CLAUDE_ENV+=(ANTHROPIC_API_KEY="$API_KEY")

SUMMARY="$LOG_DIR/summary.txt"
echo "Firma | Ergebnis | Entwurf | Schritte | Kosten USD" > "$SUMMARY"

for id in "${IDS[@]}"; do
  echo "-- Firma $id"
  mkdir -p "work/$id"
  prompt="Bearbeite die Firma $id nach CLAUDE.md. run_id: $RUN_ID"

  timeout "${TIMEOUT_MIN}m" env -i "${CLAUDE_ENV[@]}" claude -p "$prompt" "${CLAUDE_ARGS[@]}" \
    > "$LOG_DIR/$id.json" 2> "$LOG_DIR/$id.stderr"
  code=$?

  python3 - "$LOG_DIR/$id.json" "$id" "$code" >> "$SUMMARY" <<'PY'
import json, sys
path, company_id, code = sys.argv[1], sys.argv[2], int(sys.argv[3])
try:
    out = json.load(open(path, encoding="utf-8"))
except Exception:
    out = {}
result, draft = "error", "-"
last = (out.get("result") or "").strip().splitlines()[-1:] if isinstance(out.get("result"), str) else []
try:
    line = json.loads(last[0]) if last else {}
    result, draft = line.get("result", "error"), line.get("draft_id") or "-"
except ValueError:
    pass
if code == 124:
    result = "timeout"
elif code != 0 and result != "error":
    result = f"{result} (exit {code})"
cost = out.get("total_cost_usd")
print(f"{company_id} | {result} | {draft} | {out.get('num_turns', '?')} | {cost if cost is not None else '?'}")
PY
  tail -1 "$SUMMARY"

  # Personendaten (LinkedIn, Mails) nicht liegen lassen
  rm -rf "work/$id"
done

echo "== Zusammenfassung"
cat "$SUMMARY"
python3 - "$SUMMARY" <<'PY'
import sys
rows = [r.split(" | ") for r in open(sys.argv[1], encoding="utf-8").read().splitlines()[1:]]
costs = [float(r[4]) for r in rows if len(r) > 4 and r[4] not in ("?", "")]
print(f"{len(rows)} Firma(en), Kosten gesamt: {sum(costs):.2f} USD" if costs else f"{len(rows)} Firma(en)")
PY

find logs -mindepth 1 -maxdepth 1 -type d -mtime +"$LOG_KEEP_DAYS" -exec rm -rf {} + 2>/dev/null
echo "== $RUN_ID beendet $(date -u +%FT%TZ)"

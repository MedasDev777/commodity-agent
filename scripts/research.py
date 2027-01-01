"""Aufträge an Antigravity (Cloud-Agent mit echtem Browser), über den Boten agy_bridge.py.

    python3 tools/research.py "<Auftrag>"
        Recherche: z. B. Werkslisten, Verbandsverzeichnisse, Seiten in Landessprache.
        Höchstens SEARCH_RESEARCH_LIMIT pro Land (Standard 4). Gibt die Antwort als Text aus.

    python3 tools/research.py verify --country "<Land>" --name "<Firma>" --website <url>
        Unabhängige Gegenprüfung einer Firma: Schmilzt sie im Land selbst Glas?
        Antigravity bekommt keine Einschätzung von Claude mit. Das Ergebnis meldet
        dieses Skript selbst ans CRM; ohne Bestätigung nimmt das CRM die Firma nicht
        als passend an. Höchstens SEARCH_VERIFY_LIMIT pro Suchlauf.

    python3 tools/research.py verify --country "<Land>" --name "<Firma>" --website <url> --objection "<Einwand mit Quellen>"
        Genau EIN Einwand pro Firma, nur nach einer Gegenprüfung: Antigravity sieht sein
        eigenes Ergebnis und Claudes Einwand und entscheidet endgültig. Kein weiteres Hin und Her.

Modell: SEARCH_RESEARCH_MODEL (im CRM einstellbar, Standard gemini-4-neon-medium).
Jedes Gespräch wird unter logs/search/ protokolliert.
"""

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agy_bridge  # noqa: E402
import search_api  # noqa: E402

WORKDIR = Path(os.environ.get("SEARCH_WORKDIR", "."))
TIMEOUT_S = 12 * 60
VERDICTS = ("confirmed", "contradicted", "unclear")
NEED_LABEL = {"confirmed": "belegt", "likely": "wahrscheinlich", "small": "gering", "unclear": "unklar", "none": "kein Bedarf"}

RESEARCH_TASK = """Du bist Rechercheur für einen Rohstofflieferanten. Recherchiere gründlich mit deinem Browser und der Websuche.
Antworte knapp auf Deutsch, als Textzeilen im Antwortblock. Wenn du Firmen oder Werke auflistest, gib jedes als eigene
JSON-Zeile aus: {{"name": "...", "place": "...", "website": "...", "note": "...", "sources": ["url"]}}.

Auftrag: {task}"""

FIT_RULE = """Dolomit brauchen nur Werke, die selbst Glas aus Rohstoffen schmelzen (Gemenge, Schmelzwanne/Glasofen):
Floatglas/Flachglas, Behälterglas, Glasfasern, Glaswolle, selbst geschmolzenes Wirtschafts- oder Spezialglas.
Nicht passend sind: Weiterverarbeiter von zugekauftem Glas (Härten, Laminieren, Isolierglas, Spiegel, Zuschnitt),
Händler, Vertriebs- oder Dekorationstöchter eines Herstellers, der im Ausland schmilzt, Keramik ohne Glasschmelze."""

VERIFY_TASK = """Du prüfst unabhängig eine einzelne Firma für einen Dolomit-Lieferanten.
{fit}

Firma: {name} / Website: {website} / Land: {country}

Frage: Betreibt diese Firma IN {country} ein eigenes Werk mit Glasschmelze? Es zählt nur ein Werk in diesem Land.
Prüfe selbst mit dem Browser: die offizielle Website (Werke, Produktion, Technik) und mindestens eine unabhängige Quelle
(Branchenverband, Fachpresse, Nachrichten, Konzernbericht). Belege sind z. B. Schmelzwanne, Floatlinie, Ofenkapazität in
Tonnen pro Tag, Wannenreparatur.

Prüfe ausserdem, was das Werk genau herstellt (Glasart bzw. Verfahren), und ob es den Rohstoff braucht.

Im Antwortblock: 2 bis 4 Sätze Begründung auf Deutsch samt Werksort und Glasart, dann genau eine Datenzeile:
{{"verdict": "confirmed|contradicted|unclear", "plant": "<Werksort oder leer>", "product": "<Glasart bzw. Verfahren>", "need": "confirmed|likely|small|unclear|none", "stage": "operating|construction|unknown", "sources": ["<url>"]}}
confirmed = eigene Schmelze im Land belegt, und das Werk ist keine Variante ohne Bedarf. contradicted = belegt, dass dort
nicht geschmolzen wird, kein Werk im Land, oder das Werk ist eine Variante ohne Bedarf. unclear = nicht sicher belegbar.
need: confirmed = Bedarf direkt belegt (z. B. Rohstoffliste), likely = für diese Glasart üblich, small = nur geringe
Mengen, unclear = nicht feststellbar, none = fast sicher kein Bedarf. Geringer Bedarf ist KEIN Grund für contradicted.
stage: operating = Werk läuft, construction = Werk im Bau oder kurz vor dem Start, unknown = unklar. Ein Werk im Bau
mit konkretem, aktuellem Beleg (Spatenstich, Baufortschritt, Wanne bestellt, geplanter Start) ist für den Lieferanten
besonders wertvoll: dann verdict confirmed und stage construction, Stand und geplanter Start in der Begründung.
Reine Ankündigungen ohne Fortschritt seit über 2 Jahren: unclear."""

OBJECTION_TASK = """Du hast eine Firma für einen Dolomit-Lieferanten geprüft. Ein zweiter Prüfer erhebt einen Einwand.
{fit}

Firma: {name} / Website: {website} / Land: {country}
Dein bisheriges Ergebnis: {verdict}. Deine Begründung: {summary}
Einwand des zweiten Prüfers: {objection}

Regeln: Das ist die einzige Rückfrage, danach ist die Prüfung abgeschlossen. Öffne die Quellen aus dem Einwand selbst.
Ändere dein Ergebnis nur, wenn die Quellen es belegen. Bleib sonst bei deinem Ergebnis, auch wenn der Einwand
überzeugend klingt. Bist du nach dem Einwand nicht sicher, ist das Ergebnis unclear.

Im Antwortblock: 1 bis 3 Sätze, warum du bleibst oder änderst, dann genau eine Datenzeile:
{{"verdict": "confirmed|contradicted|unclear", "plant": "<Werksort oder leer>", "product": "<Glasart bzw. Verfahren>", "need": "confirmed|likely|small|unclear|none", "stage": "operating|construction|unknown", "sources": ["<url>"]}}"""


def take_budget(name: str, env_key: str, default: int) -> tuple[int, int] | None:
    """Zählt Aufträge mit. Gibt (Nummer, Limit) zurück, oder None wenn das Limit erreicht ist."""
    limit = int(os.environ.get(env_key, str(default)))
    counter = WORKDIR / name
    used = int(counter.read_text()) if counter.exists() else 0
    if used >= limit:
        return None
    counter.write_text(str(used + 1))
    return used + 1, limit


def history_path() -> Path:
    return WORKDIR / ".verifications.json"


def load_history() -> dict:
    try:
        return json.loads(history_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def domain(url: str) -> str:
    host = url.lower().split("://", 1)[-1].split("/", 1)[0]
    return host[4:] if host.startswith("www.") else host


def cmd_research(task: str) -> int:
    budget = take_budget(".research_count", "SEARCH_RESEARCH_LIMIT", 4)
    if not budget:
        print(json.dumps({"error": "research_limit_reached",
                          "hint": "Arbeite mit Websuche und Seitenabruf weiter."}, ensure_ascii=False))
        return 1
    reply = agy_bridge.ask(RESEARCH_TASK.format(task=task[:4000]), timeout_s=TIMEOUT_S, label="research")
    if not reply.ok:
        print(json.dumps({"error": "research_failed", "detail": reply.error}, ensure_ascii=False))
        return 1
    print(reply.text)
    for row in reply.rows:
        print(json.dumps(row, ensure_ascii=False))
    print(f"\n[Antigravity, {reply.seconds} s, Recherche {budget[0]} von {budget[1]} in diesem Land]")
    return 0


def fit_rule() -> str:
    """Regel für die Gegenprüfung, mit den Varianten ohne Bedarf aus dem bestätigten Profil."""
    status, info = search_api.request("GET", "/profile")
    variants = [v for v in ((info.get("profile") or {}).get("no_need") or []) if v.get("enabled")] \
        if status == 200 and info.get("confirmed_at") else []
    if not variants:
        return FIT_RULE
    lines = "\n".join(f"- {v['name']} ({v.get('industry') or '-'}): erkennbar an {v.get('signs') or '-'}" for v in variants)
    return (f"{FIT_RULE}\nAusserdem nicht passend, weil sie den Rohstoff fast sicher nicht verwenden (Varianten ohne Bedarf):\n"
            f"{lines}\nGeringer Bedarf ist dagegen passend.")


def cmd_verify(country: str, name: str, website: str, objection: str | None) -> int:
    run_id = os.environ.get("SEARCH_RUN_ID", "")
    if not run_id:
        sys.exit("Fehler: SEARCH_RUN_ID fehlt. Die Gegenprüfung läuft nur innerhalb eines Suchlaufs.")
    history = load_history()
    key = domain(website)
    previous = history.get(key)

    if objection:
        if not previous:
            print(json.dumps({"error": "no_verification_yet", "hint": "Zuerst verify ohne --objection."}, ensure_ascii=False))
            return 1
        if previous.get("objection_used"):
            print(json.dumps({"error": "objection_already_used",
                              "hint": "Pro Firma gibt es genau einen Einwand. Ergebnis steht: entscheide nach der Tabelle in CLAUDE.md.",
                              "verdict": previous["verdict"]}, ensure_ascii=False))
            return 1
        task = OBJECTION_TASK.format(fit=fit_rule(), name=name, website=website, country=country,
                                     verdict=previous["verdict"], summary=previous["summary"][:1500],
                                     objection=objection[:1500])
        label = "verify-objection"
    else:
        if previous:
            print(json.dumps({"error": "already_verified", "verdict": previous["verdict"],
                              "hint": "Diese Firma ist schon gegengeprüft. Höchstens ein Einwand mit --objection."},
                             ensure_ascii=False))
            return 1
        budget = take_budget(".verify_count", "SEARCH_VERIFY_LIMIT", 10)
        if not budget:
            print(json.dumps({"error": "verify_limit_reached",
                              "hint": "Keine Gegenprüfung mehr möglich: Diese Firma nicht eintragen, Land nicht als erschöpft markieren."},
                             ensure_ascii=False))
            return 1
        task = VERIFY_TASK.format(fit=fit_rule(), name=name, website=website, country=country)
        label = "verify"

    reply = agy_bridge.ask(task, timeout_s=TIMEOUT_S, label=label)
    data = next((r for r in reply.rows if r.get("verdict") in VERDICTS), None) if reply.ok else None
    if data:
        sources = [s for s in data.get("sources") or [] if isinstance(s, str) and s.startswith("http")][:15]
        need = data.get("need") if data.get("need") in ("confirmed", "likely", "small", "unclear", "none") else "unclear"
        stage = data.get("stage") if data.get("stage") in ("operating", "construction") else "unknown"
        result = {"verdict": data["verdict"], "plant": str(data.get("plant") or ""), "sources": sources,
                  "product": str(data.get("product") or "")[:200], "need": need, "stage": stage}
        summary = (("WERK IM BAU laut Antigravity. " if stage == "construction" else "")
                   + (f"Werk: {result['plant']}. " if result["plant"] else "")
                   + (f"Glasart: {result['product']}. " if result["product"] else "")
                   + f"Rohstoffbedarf laut Antigravity: {NEED_LABEL[need]}. " + reply.text[:3300])
    else:
        # Keine lesbare Antwort: gilt als unklar, nie als bestätigt
        result = {"verdict": "unclear", "plant": "", "sources": [], "product": "", "need": "unclear", "stage": "unknown"}
        summary = f"Gegenprüfung ohne lesbares Ergebnis: {reply.error or 'Antwortblock ohne gültige Datenzeile.'}"
    if objection:
        summary = f"Nach Einwand von Claude ({objection[:300]}): {summary}"

    history[key] = {"verdict": result["verdict"], "summary": summary, "objection_used": bool(objection)}
    history_path().write_text(json.dumps(history, ensure_ascii=False, indent=1), encoding="utf-8")

    status, _ = search_api.request("POST", "/verifications", {
        "run_id": run_id, "country": country, "company_name": name, "website": website,
        "verdict": result["verdict"], "summary": summary[:4000], "sources": result["sources"],
    })
    print(json.dumps({"verdict": result["verdict"], "plant": result["plant"], "product": result["product"],
                      "need": result["need"], "stage": result["stage"], "summary": summary,
                      "sources": result["sources"], "objection_round": bool(objection),
                      "reported_to_crm": status == 201, "seconds": reply.seconds}, ensure_ascii=False))
    return 0 if status == 201 else 1


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    if len(sys.argv) >= 2 and sys.argv[1] == "verify":
        parser = argparse.ArgumentParser(prog="research.py verify")
        parser.add_argument("--country", required=True)
        parser.add_argument("--name", required=True)
        parser.add_argument("--website", required=True)
        parser.add_argument("--objection")
        args = parser.parse_args(sys.argv[2:])
        return cmd_verify(args.country, args.name, args.website, args.objection)
    if len(sys.argv) != 2 or not sys.argv[1].strip():
        sys.exit(__doc__)
    return cmd_research(sys.argv[1].strip())


if __name__ == "__main__":
    sys.exit(main())

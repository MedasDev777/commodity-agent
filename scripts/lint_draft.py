"""Prüft einen Entwurf gegen die festen Regeln des Handbooks, bevor er gespeichert wird.

    python3 scripts/lint_draft.py <draft.json> [--kind standard|qualifying|forward_request|generic_inbox]

    standard         normale Erstmail (4, 6.3, 7)
    qualifying       Erstmail mit ehrlicher Rückfrage zur Technik statt Pain Point (8.2)
    forward_request  Bitte um Weiterleitung an falsche Abteilung (8.4)
    generic_inbox    nur info@ o. ä. vorhanden (8.3)

Exit 0: keine Fehler (Warnungen erlaubt). Exit 1: mindestens ein Fehler.
Prüft nur, was sich maschinell prüfen lässt. Inhalt und Fakten prüft der Agent selbst.
"""

import json
import re
import sys
from pathlib import Path

WORD = re.compile(r"[A-Za-zÀ-ÿĀ-ž0-9'’-]+")
YEAR = re.compile(r"\b(19|20)\d\d\b")
SIGNOFF = re.compile(r"^(Warm regards|Best regards|Kind regards|Thank you and warm regards)", re.I)
OTHER_INCOTERMS = re.compile(r"\b(EXW|FCA|FAS|CPT|CIP|DAP|DPU|DDP|CIF)\b")


def words(text: str) -> int:
    return len(WORD.findall(text))


def lint(draft: dict, kind: str) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    status = draft.get("status")

    if status != "ready":
        if not draft.get("flags"):
            errors.append("Ohne Mailtext braucht es mindestens einen Hinweis in flags.")
        return errors, warnings

    subject = (draft.get("subject") or "").strip()
    body = (draft.get("body") or "").strip()
    if not subject or not body:
        return ["subject und body sind Pflicht."], warnings

    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
    lower = body.lower()

    # --- für alle Arten ---------------------------------------------------
    if any(m != "Şişecam" for m in re.findall(r"[SŞsş][iıİ][sşSŞ]ecam", body)):
        errors.append("Şişecam immer mit Ş und ş schreiben (7).")
    if "quarry" in lower:
        errors.append("Nie 'quarry', immer 'mine' (4⑥).")
    if re.search(r"calendly|cal\.com|meetings\.hubspot|book a (call|meeting)", lower):
        errors.append("Kein Kalenderlink in der ersten Mail (7).")
    if re.search(r"\b(primary|main|sole) supplier\b", lower):
        errors.append("Medas nie als Haupt- oder Alleinlieferant positionieren (7).")
    if OTHER_INCOTERMS.search(body):
        errors.append("Nur FOB oder CFR nennen (9).")
    if re.search(r"\b\d+([.,]\d+)?\s*(€|eur|usd|\$)\s*(/|per)\s*(t|ton|tonne)", lower):
        errors.append("Kein Preis in der Mail (9: Preise nur nach Freigabe).")
    if not re.match(r"^(Hi|Dear)\b", paragraphs[0]) and kind != "generic_inbox":
        errors.append("Begrüssung mit 'Hi [Vorname],' oder formell 'Dear ...' (4②, 8.6).")
    if re.match(r"^(Hello|To whom)", paragraphs[0], re.I):
        errors.append("Nie 'Hello' oder 'To Whom It May Concern' (4②).")
    if not any(SIGNOFF.match(p) for p in paragraphs):
        errors.append("Grussformel mit Unterschrift fehlt.")

    if kind in ("forward_request", "generic_inbox"):
        if words(body) > 120:
            warnings.append(f"Weiterleitungen sollen kurz sein, hier {words(body)} Wörter (8.3/8.4).")
        return errors, warnings

    # --- Erstmail (standard / qualifying) -------------------------------------
    hooks = [h.strip() for h in subject.split(" + ")]
    if hooks[-1] != "Marmara Island":
        errors.append("Betreff muss mit ' + Marmara Island' enden (4①).")
    if len(hooks) - 1 > 2:
        errors.append(f"Betreff hat {len(hooks) - 1} Hooks, maximal 2 (4①).")
    if len(hooks) - 1 < 1:
        errors.append("Betreff braucht mindestens einen Hook vor 'Marmara Island' (4①).")

    sign_index = next((i for i, p in enumerate(paragraphs) if SIGNOFF.match(p)), len(paragraphs))
    core = paragraphs[1:sign_index]
    count = words("\n".join(core))
    if not 95 <= count <= 199:
        errors.append(f"Länge {count} Wörter, Ziel 95–199 ohne Begrüssung, Unterschrift und PS (6.3).")

    intro_index = next((i for i, p in enumerate(core) if p.startswith("I'm ")), None)
    if intro_index is None:
        errors.append("Firmenvorstellung 'I'm [Niels/Dili] from Medas Dolomite. ...' fehlt (4④).")
    else:
        if "Marmara Island" not in core[intro_index] or "only for glass manufacturers" not in core[intro_index]:
            warnings.append("Firmenvorstellung weicht vom festen Satz ab (4④).")
        opener = core[:intro_index]
        if opener:  # ohne Einstieg = dünnes Profil (8.6), dann nichts zu prüfen
            text = " ".join(opener)
            if YEAR.search(text):
                errors.append("Keine Jahreszahl im Einstieg, Dauer statt Datum (v11.1, 4③).")
            if re.search(r"\bsince\b", text, re.I):
                errors.append("Kein 'since' im Einstieg (v11.1, 4③).")
            if re.search(r"\byou(r|rs|'re|'ve)?\b", text, re.I):
                errors.append("Kein 'you/your' im Einstieg, neutral in der dritten Person (4③).")
            sentences = [s for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]
            if len(sentences) > 3:
                warnings.append(f"Einstieg hat {len(sentences)} Sätze, maximal 2–3 (4③).")

        rest = core[intro_index + 1:]
        if rest:
            pain = rest[0]
            if kind == "standard" and pain.rstrip().endswith("?"):
                errors.append("Pain Point endet mit Frage. Standard ist eine Aussage (4a); für 8.2 --kind qualifying.")
            if len(rest) > 1 and re.match(r"^(if so|if yes)\b", rest[1], re.I):
                errors.append("Value Prop nie mit 'If so' an den Pain Point hängen (3, 4⑤).")
            if "Şişecam" not in " ".join(rest):
                errors.append("Value Prop nennt Şişecam nicht (4⑥).")
            if "mine" not in " ".join(rest).lower():
                warnings.append("Value Prop erwähnt die eigene Mine nicht (4⑥).")

    if "if so, we" in lower:
        errors.append("'If so, we ...' verbindet Pain Point und Value Prop (3).")
    if not any(p.startswith("PS:") for p in paragraphs):
        errors.append("PS zum Glass Under Pressure Report fehlt (4⑧).")
    cta_hits = len(re.findall(r"\b(TDS|sample|quote)\b", " ".join(p for p in paragraphs if not p.startswith("PS:")), re.I))
    if cta_hits == 0:
        warnings.append("Kein Call to Action gefunden (TDS, Sample) (4⑦).")
    if lower.count("reaching out") + lower.count("reach out") > 1:
        warnings.append("'reach out' kommt mehrfach vor, Bridge-Formulierung variieren (6.2).")

    return errors, warnings


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    args = sys.argv[1:]
    if not args:
        sys.exit(__doc__)
    kind = "standard"
    if "--kind" in args:
        kind = args[args.index("--kind") + 1]
        if kind not in ("standard", "qualifying", "forward_request", "generic_inbox"):
            sys.exit(f"Unbekannte Art: {kind}")
    draft = json.loads(Path(args[0]).read_text(encoding="utf-8"))
    errors, warnings = lint(draft, kind)
    for e in errors:
        print("FEHLER:", e)
    for w in warnings:
        print("WARNUNG:", w)
    print("OK" if not errors else f"{len(errors)} Fehler")
    sys.exit(1 if errors else 0)

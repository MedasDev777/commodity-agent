"""Zugriff des Agents auf das Dolomite CRM.

    python3 scripts/crm.py queue                         # bereite Firmen (IDs) und wartende Firmen
    python3 scripts/crm.py company <id> --out <ordner>   # Firmendaten + LinkedIn-Dokumente speichern
    python3 scripts/crm.py assign-owner <person-id>      # Owner vergeben lassen (abwechselnd Niels/Dili)
    python3 scripts/crm.py save <draft.json>             # Entwurf oder Ergebnis im CRM speichern

Das Token wird aus .env gelesen und nie ausgegeben. So landet es weder in
Befehlen noch im Verlauf des Agents. Nur Python-Standardbibliothek.
"""

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXTENSIONS = {"application/pdf": "pdf", "image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}


def load_env() -> dict[str, str]:
    env = {}
    path = ROOT / ".env"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                env[key.strip()] = value.strip().strip('"').strip("'")
    return env


ENV = load_env()
BASE = ENV.get("CRM_URL", "").rstrip("/") + "/api/agent"
TOKEN = ENV.get("AGENT_API_TOKEN", "")


def request(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    if not TOKEN or not ENV.get("CRM_URL"):
        sys.exit("Fehler: CRM_URL oder AGENT_API_TOKEN fehlt in .env")
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Authorization", f"Bearer {TOKEN}")
    if data is not None:
        req.add_header("Content-Type", "application/json; charset=utf-8")
    try:
        with urllib.request.urlopen(req, timeout=90) as res:
            return res.status, json.loads(res.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        try:
            return err.code, json.loads(err.read().decode("utf-8"))
        except ValueError:
            return err.code, {"error": f"http_{err.code}"}


def api(method: str, path: str, body: dict | None = None, ok: tuple[int, ...] = (200, 201)) -> dict:
    """Für run_agent.py: wirft RuntimeError statt das Programm zu beenden."""
    status, data = request(method, path, body)
    if status not in ok:
        raise RuntimeError(f"CRM {method} {path}: HTTP {status} {data}")
    return data


def download(url: str, target: Path) -> None:
    with urllib.request.urlopen(url, timeout=120) as res:
        target.write_bytes(res.read())


def cmd_queue() -> None:
    status, data = request("GET", "/queue")
    if status != 200:
        sys.exit(f"Fehler {status}: {data}")
    print(json.dumps(data, ensure_ascii=False, indent=1))


def cmd_company(company_id: str, out: Path) -> None:
    status, data = request("GET", f"/companies/{company_id}")
    if status != 200:
        sys.exit(f"Fehler {status}: {data}")

    docs_dir = out / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)
    for person in data["people"]:
        for i, doc in enumerate(person.get("documents", [])):
            if not doc.get("url"):
                doc["local_path"] = None
                continue
            name = f"{person['last_name']}_{person['first_name']}_{i}.{EXTENSIONS.get(doc['content_type'], 'bin')}"
            target = docs_dir / "".join(c if c.isalnum() or c in "._-" else "_" for c in name)
            with urllib.request.urlopen(doc["url"], timeout=60) as res:
                target.write_bytes(res.read())
            doc["local_path"] = str(target.relative_to(ROOT)).replace("\\", "/")
            doc.pop("url")  # Signierte Links laufen ab und gehören nicht in den Verlauf

    (out / "company.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"Gespeichert: {(out / 'company.json').relative_to(ROOT)}")
    c = data["company"]
    print(f"Firma: {c['name']} | Land: {c['country']} | Website: {c['website'] or '-'} | Status: {c['status']}")
    for p in data["people"]:
        mails = p["email_history"]
        sent = sum(e["direction"] == "sent" for e in mails["emails"])
        received = len(mails["emails"]) - sent
        contacted = {True: "schon angeschrieben", False: "noch nie angeschrieben", None: "unbekannt"}[
            mails.get("already_contacted")
        ]
        docs = [d["local_path"] for d in p["documents"]]
        print(
            f"- {p['first_name']} {p['last_name']} | {p['role']} | Owner: {p['owner'] or '-'} | "
            f"E-Mail: {'ja' if p['email'] else 'nein'} | Dokumente: {docs or '-'} | "
            f"Mails: {mails['status']} ({sent} gesendet, {received} empfangen, {contacted})"
        )
    print(f"Letzte Entwürfe anderer Firmen: {len(data['recent_drafts'])}")


def cmd_assign_owner(person_id: str) -> None:
    # run_agent.py setzt AGENT_RUN_ID, damit die Vergabe im CRM beim richtigen Lauf erscheint
    run_id = os.environ.get("AGENT_RUN_ID") or None
    status, data = request("POST", f"/people/{person_id}/assign-owner", {"run_id": run_id})
    print(json.dumps({"http_status": status, **data}, ensure_ascii=False))
    if status != 200:
        sys.exit(1)


def cmd_save(path: Path) -> None:
    draft = json.loads(path.read_text(encoding="utf-8"))
    status, data = request("POST", "/drafts", draft)
    print(json.dumps({"http_status": status, **data}, ensure_ascii=False))
    if status != 201:
        sys.exit(1)


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    args = sys.argv[1:]
    if args[:1] == ["queue"]:
        cmd_queue()
    elif args[:1] == ["company"] and len(args) == 4 and args[2] == "--out":
        cmd_company(args[1], ROOT / args[3])
    elif args[:1] == ["assign-owner"] and len(args) == 2:
        cmd_assign_owner(args[1])
    elif args[:1] == ["save"] and len(args) == 2:
        cmd_save(ROOT / args[1])
    else:
        sys.exit(__doc__)

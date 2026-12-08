#!/usr/bin/env python3
"""
Incidentrapport — tweetalige incidentverslagen (EN + NL).

Je plakt een ruwe melding, noemt de verantwoordelijke partij, en de app maakt
daar een zakelijk incidentrapport van in het Engels én het Nederlands.

Gebruik:
  python3 engine/server.py --poort 8240

Alleen de standaardbibliotheek; geen pip, geen node.
"""

import argparse
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP_DIR = HERE.parent
WEB_DIR = APP_DIR / "web"
VERSIE = (APP_DIR / "version.txt").read_text(encoding="utf-8").strip() if (APP_DIR / "version.txt").exists() else "1.0.0"

DATA_DIR = Path(os.environ.get("INCIDENT_DATA", APP_DIR / "data"))
DB_PAD = DATA_DIR / "incidentrapport.db"
POORT = int(os.environ.get("INCIDENT_POORT", "8240"))
HOST = os.environ.get("INCIDENT_HOST", "0.0.0.0")

STANDAARD_AI_BASE = "https://openrouter.ai/api/v1"
STANDAARD_AI_MODEL = "openai/gpt-4o-mini"

_db_lock = threading.RLock()
_db = None


# ──────────────────────────────────────────────────────────────────────────────
# Database
# ──────────────────────────────────────────────────────────────────────────────

SCHEMA = """
CREATE TABLE IF NOT EXISTS gebruikers (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  naam TEXT UNIQUE NOT NULL,
  rol TEXT NOT NULL DEFAULT 'kijker',
  zout TEXT NOT NULL,
  hash TEXT NOT NULL,
  aangemaakt TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessies (
  sleutel TEXT PRIMARY KEY,
  gebruiker_id INTEGER NOT NULL,
  vervalt TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS instellingen (
  sleutel TEXT PRIMARY KEY,
  waarde TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rapporten (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  nummer TEXT NOT NULL,
  titel_nl TEXT NOT NULL DEFAULT '',
  titel_en TEXT NOT NULL DEFAULT '',
  ernst TEXT NOT NULL DEFAULT 'klein',
  event TEXT NOT NULL DEFAULT '',
  datum TEXT NOT NULL DEFAULT '',
  partij TEXT NOT NULL DEFAULT '',
  brontaal TEXT NOT NULL DEFAULT 'nl',
  invoer TEXT NOT NULL DEFAULT '',
  data_json TEXT NOT NULL DEFAULT '{}',
  md_en TEXT NOT NULL DEFAULT '',
  md_nl TEXT NOT NULL DEFAULT '',
  door TEXT NOT NULL DEFAULT '',
  aangemaakt TEXT NOT NULL,
  bijgewerkt TEXT NOT NULL
);
"""

STANDAARD_INSTELLINGEN = {
    "ai_sleutel": "",
    "ai_model": STANDAARD_AI_MODEL,
    "ai_base": STANDAARD_AI_BASE,
    "brontaal": "nl",
}


def db_open() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PAD, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    for sleutel, waarde in STANDAARD_INSTELLINGEN.items():
        conn.execute("INSERT OR IGNORE INTO instellingen (sleutel, waarde) VALUES (?, ?)", (sleutel, waarde))
    conn.commit()
    return conn


def db() -> sqlite3.Connection:
    global _db
    if _db is None:
        _db = db_open()
    return _db


def nu() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def instellingen() -> dict:
    with _db_lock:
        rijen = db().execute("SELECT sleutel, waarde FROM instellingen").fetchall()
    waarden = dict(STANDAARD_INSTELLINGEN)
    waarden.update({r["sleutel"]: r["waarde"] for r in rijen})
    return waarden


def instelling_zet(sleutel: str, waarde: str) -> None:
    with _db_lock:
        conn = db()
        conn.execute(
            "INSERT INTO instellingen (sleutel, waarde) VALUES (?, ?) "
            "ON CONFLICT(sleutel) DO UPDATE SET waarde = excluded.waarde",
            (sleutel, waarde),
        )
        conn.commit()


# ──────────────────────────────────────────────────────────────────────────────
# Wachtwoorden en sessies
# ──────────────────────────────────────────────────────────────────────────────

def wachtwoord_hash(wachtwoord: str, zout: str | None = None) -> tuple[str, str]:
    zout = zout or secrets.token_hex(16)
    digest = hashlib.scrypt(wachtwoord.encode("utf-8"), salt=zout.encode("utf-8"), n=2 ** 14, r=8, p=1, dklen=32)
    return zout, digest.hex()


def wachtwoord_klopt(wachtwoord: str, zout: str, opgeslagen: str) -> bool:
    _, berekend = wachtwoord_hash(wachtwoord, zout)
    return hmac.compare_digest(berekend, opgeslagen)


def sessie_maak(gebruiker_id: int) -> str:
    sleutel = secrets.token_urlsafe(32)
    vervalt = datetime.fromtimestamp(time.time() + 120 * 86400, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with _db_lock:
        conn = db()
        conn.execute("DELETE FROM sessies WHERE vervalt < ?", (nu(),))
        conn.execute("INSERT INTO sessies (sleutel, gebruiker_id, vervalt) VALUES (?, ?, ?)", (sleutel, gebruiker_id, vervalt))
        conn.commit()
    return sleutel


def sessie_gebruiker(sleutel: str | None) -> dict | None:
    if not sleutel:
        return None
    with _db_lock:
        rij = db().execute(
            "SELECT g.id, g.naam, g.rol FROM sessies s JOIN gebruikers g ON g.id = s.gebruiker_id "
            "WHERE s.sleutel = ? AND s.vervalt > ?",
            (sleutel, nu()),
        ).fetchone()
    return dict(rij) if rij else None


def sessie_weg(sleutel: str | None) -> None:
    if not sleutel:
        return
    with _db_lock:
        conn = db()
        conn.execute("DELETE FROM sessies WHERE sleutel = ?", (sleutel,))
        conn.commit()


def gebruikers_aantal() -> int:
    with _db_lock:
        return db().execute("SELECT COUNT(*) FROM gebruikers").fetchone()[0]


# ──────────────────────────────────────────────────────────────────────────────
# AI (OpenRouter-compatible)
# ──────────────────────────────────────────────────────────────────────────────

SYSTEEM_PROMPT = """Je bent een technisch schrijver voor uitzend- en broadcastoperaties (MCR, LiveCenter, uplink/download, commentaar- en IS-ketens). Je krijgt een ruwe incidentmelding en schrijft daaruit een tickettekst zoals die in een uitzendticket hoort — in het Engels én in het Nederlands.

Vorm per taal (dit is de vorm die de gebruiker wil, houd je er strikt aan):
- Regel 1: de kop `## Incident Description` (Engels) of `## Incident omschrijving` (Nederlands).
- Daarna 1 tot 6 bullets met `• `, elk één feit of gebeurtenis, in chronologische volgorde. Soms is één alinea genoeg; soms vijf bullets.
- Noem daarin de feiten: wat er was afgesproken/geboekt, wat er misging, wie is gebeld, wat er is besloten en op welk tijdstip (tijden letterlijk overnemen, 24-uurs, ook seconden).
- Staan er regels als `EVT 34: Live impact between 19:53:15 - 19:55:05` in de melding, neem die dan letterlijk op als eigen bullet.
- Bevat de melding een conclusie over de oorzaak of waar het probleem lag (bijv. "not from site, but incoming to us"), sluit dan af met `• Concluding: ...` (EN) of `• Concluderend: ...` (NL).
- Sluit altijd af met één bullet die de verantwoordelijke partij expliciet noemt: `• Responsible: <partij> – <wat zij deden of nalieten>.` (EN) en `• Verantwoordelijk: <partij> – <wat zij deden of nalieten>.` (NL).
- Is er geen verantwoordelijke partij opgegeven, leid die dan zelf af uit de melding: wie leverde het signaal, wie nam de beslissing, wie veroorzaakte het probleem. Verzin nooit een partijnaam; noem alleen namen die in de melding staan.
- Geen inleiding, geen samenvatting, geen kopjes zoals "Summary", geen mening of schuld buiten wat de melding zegt.
- Gebruik geen naam van de melder; schrijf vanuit het systeem/de operatie ("LiveCenter noticed…", "we corrected…").

Harde regels:
- Verzin niets. Alleen feiten uit de melding; namen van partijen, systemen, sporen/pairs en tijden precies overnemen.
- Wat onbekend is, laat je weg. Verzin geen oorzaak of oplossing.
- De Engelse en Nederlandse tekst bevatten exact dezelfde inhoud; het is geen vrije vertaling.
- Toon: zakelijk, feitelijk, alsof je het aan een klant of eindregie stuurt.

Antwoord UITSLUITEND met geldige JSON, zonder uitleg en zonder codeblok-tekens:
{
  "en": {"titel": "korte titel voor de lijst", "tekst": "## Incident Description\\n\\n• ..."},
  "nl": {"titel": "korte titel voor de lijst", "tekst": "## Incidentbeschrijving\\n\\n• ..."}
}
"""


class AiFout(Exception):
    pass


def ai_vraag(invoer: str, verantwoordelijke: str, event: str, datum: str, brontaal: str) -> dict:
    inst = instellingen()
    sleutel = (inst.get("ai_sleutel") or "").strip()
    if not sleutel:
        raise AiFout("Er is nog geen AI-sleutel ingesteld. Ga naar Instellingen en plak je OpenRouter-sleutel.")

    model = (inst.get("ai_model") or STANDAARD_AI_MODEL).strip()
    base = (inst.get("ai_base") or STANDAARD_AI_BASE).rstrip("/")

    gebruikers_prompt = (
        f"Evenement / productie: {event or 'niet opgegeven'}\n"
        f"Datum en tijd: {datum or 'niet opgegeven'}\n"
        f"Verantwoordelijke partij volgens de melder: {verantwoordelijke or 'niet opgegeven'}\n"
        f"Brontaal van de melding: {'Nederlands' if brontaal == 'nl' else 'Engels'}\n\n"
        f"Ruwe melding:\n\"\"\"\n{invoer.strip()}\n\"\"\""
    )

    lading = json.dumps({
        "model": model,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": SYSTEEM_PROMPT},
            {"role": "user", "content": gebruikers_prompt},
        ],
    }).encode("utf-8")

    verzoek = urllib.request.Request(
        base + "/chat/completions",
        data=lading,
        headers={
            "Authorization": f"Bearer {sleutel}",
            "Content-Type": "application/json",
            "HTTP-Referer": "http://incidentrapport.local",
            "X-Title": "Incidentrapport",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(verzoek, timeout=180) as antwoord:
            tekst = antwoord.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")[:400]
        if e.code in (401, 403):
            raise AiFout("De AI-sleutel werd geweigerd (401/403). Controleer de sleutel bij Instellingen.") from None
        if e.code == 429:
            raise AiFout("De AI-dienst geeft 'te veel verzoeken' (429). Probeer het over een minuut opnieuw.") from None
        raise AiFout(f"De AI-dienst gaf fout {e.code}: {detail}") from None
    except urllib.error.URLError as e:
        raise AiFout(f"Geen verbinding met de AI-dienst ({e.reason}). Controleer het adres bij Instellingen.") from None
    except TimeoutError:
        raise AiFout("De AI-dienst antwoordde niet binnen 3 minuten. Probeer het opnieuw.") from None

    try:
        antwoord_json = json.loads(tekst)
        inhoud = antwoord_json["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError):
        raise AiFout("Het antwoord van de AI was niet leesbaar. Probeer het opnieuw.") from None

    data = json_uit_tekst(inhoud)
    return normaliseer_rapport(data)


def json_uit_tekst(tekst: str) -> dict:
    """Haalt het JSON-object uit een modelantwoord, ook met ```-hekken ervoor."""
    tekst = tekst.strip()
    tekst = re.sub(r"^```(?:json)?\s*", "", tekst)
    tekst = re.sub(r"\s*```$", "", tekst)
    start, eind = tekst.find("{"), tekst.rfind("}")
    if start == -1 or eind == -1 or eind <= start:
        raise AiFout("Het antwoord van de AI bevatte geen rapport. Probeer het opnieuw.")
    try:
        return json.loads(tekst[start:eind + 1])
    except ValueError:
        raise AiFout("Het antwoord van de AI was geen geldige JSON. Probeer het opnieuw.") from None


def _tekst(waarde) -> str:
    if waarde is None:
        return ""
    if isinstance(waarde, (int, float)):
        return str(waarde)
    if not isinstance(waarde, str):
        return ""
    return waarde.strip()


def normaliseer_taal(deel: dict, taal: str) -> dict:
    deel = deel if isinstance(deel, dict) else {}
    tekst = _tekst(deel.get("tekst"))
    if not tekst:
        # Sommige modellen leveren een lijst bullets in plaats van één tekstblok.
        blokken = [_tekst(x) for x in (deel.get("alineas") or deel.get("bullets") or []) if _tekst(x)]
        kop = "Incident Description" if taal == "en" else "Incident omschrijving"
        tekst = f"## {kop}\n\n" + "\n\n".join(f"• {b.lstrip('•- ').strip()}" for b in blokken)
    return {"titel": _tekst(deel.get("titel")), "tekst": tekst}


def normaliseer_rapport(data: dict) -> dict:
    data = data if isinstance(data, dict) else {}
    en = normaliseer_taal(data.get("en") or {}, "en")
    nl = normaliseer_taal(data.get("nl") or {}, "nl")
    if not en["tekst"] or not nl["tekst"]:
        raise AiFout("De AI gaf geen volledige tekst in beide talen terug. Probeer het opnieuw.")
    if not nl["titel"]:
        nl["titel"] = en["titel"] or "Incident"
    if not en["titel"]:
        en["titel"] = nl["titel"]
    return {"en": en, "nl": nl}


def _kop_regel(tekst: str, taal: str) -> str:
    """Zorgt dat het blok met de juiste kop begint."""
    tekst = tekst.strip()
    if tekst.startswith("#"):
        return tekst
    kop = "Incident Description" if taal == "en" else "Incident omschrijving"
    return f"## {kop}\n\n{tekst}"


def md_voor(rapport_data: dict, taal: str) -> str:
    return _kop_regel(rapport_data[taal]["tekst"], taal) + "\n"


# ──────────────────────────────────────────────────────────────────────────────
# Rapporten
# ──────────────────────────────────────────────────────────────────────────────

def volgend_nummer() -> str:
    jaar = datetime.now().year
    with _db_lock:
        rij = db().execute("SELECT COUNT(*) FROM rapporten WHERE nummer LIKE ?", (f"IR-{jaar}-%",)).fetchone()
    return f"IR-{jaar}-{rij[0] + 1:04d}"


def rapport_bewaren(invoer, verantwoordelijke, event, datum, brontaal, data, gebruiker) -> dict:
    nummer = volgend_nummer()
    aangemaakt = nu()
    md_en = md_voor(data, "en")
    md_nl = md_voor(data, "nl")
    with _db_lock:
        conn = db()
        cur = conn.execute(
            "INSERT INTO rapporten (nummer, titel_nl, titel_en, ernst, event, datum, partij, brontaal, invoer,"
            " data_json, md_en, md_nl, door, aangemaakt, bijgewerkt) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                nummer, data["nl"]["titel"], data["en"]["titel"], "klein", event, datum,
                verantwoordelijke, brontaal, invoer, json.dumps(data, ensure_ascii=False), md_en, md_nl,
                gebruiker["naam"], aangemaakt, aangemaakt,
            ),
        )
        conn.commit()
        nieuwe_id = cur.lastrowid
    return haal_rapport(nieuwe_id)


def haal_rapport(rapport_id: int) -> dict | None:
    with _db_lock:
        rij = db().execute("SELECT * FROM rapporten WHERE id = ?", (rapport_id,)).fetchone()
    if not rij:
        return None
    item = dict(rij)
    try:
        item["data"] = json.loads(item.pop("data_json") or "{}")
    except ValueError:
        item["data"] = {}
    return item


def lijst_rapporten(zoek: str = "") -> list[dict]:
    sql = ("SELECT id, nummer, titel_nl, titel_en, ernst, event, datum, partij, brontaal, door, aangemaakt "
           "FROM rapporten")
    args: tuple = ()
    if zoek:
        sql += " WHERE titel_nl LIKE ? OR titel_en LIKE ? OR event LIKE ? OR partij LIKE ? OR nummer LIKE ? OR invoer LIKE ?"
        like = f"%{zoek}%"
        args = (like, like, like, like, like, like)
    sql += " ORDER BY id DESC LIMIT 200"
    with _db_lock:
        rijen = db().execute(sql, args).fetchall()
    return [dict(r) for r in rijen]


def export_tekst(rapport: dict, taal: str) -> str:
    if taal == "en":
        return rapport["md_en"]
    if taal == "nl":
        return rapport["md_nl"]
    return f"{rapport['md_en']}\n\n---\n\n{rapport['md_nl']}"


# ──────────────────────────────────────────────────────────────────────────────
# HTTP
# ──────────────────────────────────────────────────────────────────────────────

class Fout(Exception):
    def __init__(self, code: int, melding: str):
        self.code = code
        self.melding = melding
        super().__init__(melding)


class Handler(BaseHTTPRequestHandler):
    server_version = "Incidentrapport/" + VERSIE
    sys_version = ""
    protocol_version = "HTTP/1.0"

    # ---- hulpjes -----------------------------------------------------------
    def log_message(self, format, *args):
        sys.stderr.write("%s  %s\n" % (datetime.now().strftime("%H:%M:%S"), format % args))

    def stuur_json(self, data, status: int = 200, extra_headers: dict | None = None):
        lijf = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(lijf)))
        self.send_header("Cache-Control", "no-store")
        for naam, waarde in (extra_headers or {}).items():
            self.send_header(naam, waarde)
        self.end_headers()
        self.wfile.write(lijf)

    def stuur_tekst(self, tekst: str, status: int = 200, content_type: str = "text/plain; charset=utf-8",
                    extra_headers: dict | None = None):
        lijf = tekst.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(lijf)))
        for naam, waarde in (extra_headers or {}).items():
            self.send_header(naam, waarde)
        self.end_headers()
        self.wfile.write(lijf)

    def lees_body(self) -> dict:
        lengte = int(self.headers.get("Content-Length") or 0)
        if lengte <= 0:
            return {}
        if lengte > 2_000_000:
            raise Fout(413, "Dat verzoek is te groot.")
        ruw = self.rfile.read(lengte)
        try:
            data = json.loads(ruw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise Fout(400, "Ongeldig verzoek.") from None
        if not isinstance(data, dict):
            raise Fout(400, "Ongeldig verzoek.")
        return data

    def koekje(self, naam: str) -> str | None:
        ruw = self.headers.get("Cookie") or ""
        for deel in ruw.split(";"):
            if "=" in deel:
                sleutel, waarde = deel.split("=", 1)
                if sleutel.strip() == naam:
                    return waarde.strip()
        return None

    def gebruiker(self) -> dict | None:
        return sessie_gebruiker(self.koekje("ir_sessie"))

    def eis_gebruiker(self) -> dict:
        gebruiker = self.gebruiker()
        if not gebruiker:
            raise Fout(401, "Log eerst in.")
        return gebruiker

    def eis_beheerder(self) -> dict:
        gebruiker = self.eis_gebruiker()
        if gebruiker["rol"] != "beheerder":
            raise Fout(403, "Alleen de beheerder kan dit.")
        return gebruiker

    def eis_csrf(self):
        if self.headers.get("X-Incidentrapport") != "1":
            raise Fout(400, "Ongeldig verzoek (beveiligingskop ontbreekt).")

    # ---- router ------------------------------------------------------------
    def do_GET(self):
        try:
            self.route("GET")
        except Fout as f:
            self.stuur_json({"fout": f.melding}, f.code)
        except Exception as e:  # noqa: BLE001
            self.log_message("interne fout: %s", e)
            self.stuur_json({"fout": "Er ging iets mis aan de serverkant."}, 500)

    def do_POST(self):
        try:
            self.route("POST")
        except Fout as f:
            self.stuur_json({"fout": f.melding}, f.code)
        except Exception as e:  # noqa: BLE001
            self.log_message("interne fout: %s", e)
            self.stuur_json({"fout": "Er ging iets mis aan de serverkant."}, 500)

    def do_PUT(self):
        try:
            self.route("PUT")
        except Fout as f:
            self.stuur_json({"fout": f.melding}, f.code)
        except Exception as e:  # noqa: BLE001
            self.log_message("interne fout: %s", e)
            self.stuur_json({"fout": "Er ging iets mis aan de serverkant."}, 500)

    def do_DELETE(self):
        try:
            self.route("DELETE")
        except Fout as f:
            self.stuur_json({"fout": f.melding}, f.code)
        except Exception as e:  # noqa: BLE001
            self.log_message("interne fout: %s", e)
            self.stuur_json({"fout": "Er ging iets mis aan de serverkant."}, 500)

    def route(self, methode: str):
        pad = urllib.parse.urlsplit(self.path).path
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)

        if methode == "GET" and pad == "/health":
            return self.stuur_json({"ok": True, "versie": VERSIE})

        if methode == "GET" and pad == "/api/status":
            gebruiker = self.gebruiker()
            inst = instellingen()
            return self.stuur_json({
                "versie": VERSIE,
                "eerste_gebruiker": gebruikers_aantal() == 0,
                "ingelogd": bool(gebruiker),
                "gebruiker": gebruiker,
                "is_beheerder": bool(gebruiker and gebruiker["rol"] == "beheerder"),
                "ai_klaar": bool((inst.get("ai_sleutel") or "").strip()),
            })

        if methode == "POST" and pad == "/api/account":
            self.eis_csrf()
            data = self.lees_body()
            if gebruikers_aantal() > 0:
                raise Fout(403, "Er bestaat al een account. Log in.")
            naam = (data.get("naam") or "").strip()
            wachtwoord = data.get("wachtwoord") or ""
            if len(naam) < 2:
                raise Fout(400, "Vul een naam van minstens 2 tekens in.")
            if len(wachtwoord) < 8:
                raise Fout(400, "Kies een wachtwoord van minstens 8 tekens.")
            zout, digest = wachtwoord_hash(wachtwoord)
            with _db_lock:
                conn = db()
                conn.execute(
                    "INSERT INTO gebruikers (naam, rol, zout, hash, aangemaakt) VALUES (?, 'beheerder', ?, ?, ?)",
                    (naam, zout, digest, nu()),
                )
                conn.commit()
                gebruiker_id = conn.execute("SELECT id FROM gebruikers WHERE naam = ?", (naam,)).fetchone()[0]
            sleutel = sessie_maak(gebruiker_id)
            return self.stuur_json(
                {"ok": True, "gebruiker": {"id": gebruiker_id, "naam": naam, "rol": "beheerder"}},
                extra_headers={"Set-Cookie": f"ir_sessie={sleutel}; HttpOnly; SameSite=Lax; Path=/; Max-Age={120*86400}"},
            )

        if methode == "POST" and pad == "/api/login":
            self.eis_csrf()
            data = self.lees_body()
            naam = (data.get("naam") or "").strip()
            wachtwoord = data.get("wachtwoord") or ""
            with _db_lock:
                rij = db().execute("SELECT * FROM gebruikers WHERE naam = ?", (naam,)).fetchone()
            if not rij or not wachtwoord_klopt(wachtwoord, rij["zout"], rij["hash"]):
                raise Fout(401, "Naam of wachtwoord klopt niet.")
            sleutel = sessie_maak(rij["id"])
            return self.stuur_json(
                {"ok": True, "gebruiker": {"id": rij["id"], "naam": rij["naam"], "rol": rij["rol"]}},
                extra_headers={"Set-Cookie": f"ir_sessie={sleutel}; HttpOnly; SameSite=Lax; Path=/; Max-Age={120*86400}"},
            )

        if methode == "POST" and pad == "/api/logout":
            self.eis_csrf()
            sessie_weg(self.koekje("ir_sessie"))
            return self.stuur_json({"ok": True}, extra_headers={"Set-Cookie": "ir_sessie=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0"})

        if methode == "POST" and pad == "/api/wachtwoord":
            self.eis_csrf()
            gebruiker = self.eis_gebruiker()
            data = self.lees_body()
            with _db_lock:
                rij = db().execute("SELECT * FROM gebruikers WHERE id = ?", (gebruiker["id"],)).fetchone()
            if not rij or not wachtwoord_klopt(data.get("oud") or "", rij["zout"], rij["hash"]):
                raise Fout(400, "Het huidige wachtwoord klopt niet.")
            nieuw = data.get("nieuw") or ""
            if len(nieuw) < 8:
                raise Fout(400, "Kies een wachtwoord van minstens 8 tekens.")
            zout, digest = wachtwoord_hash(nieuw)
            with _db_lock:
                conn = db()
                conn.execute("UPDATE gebruikers SET zout = ?, hash = ? WHERE id = ?", (zout, digest, gebruiker["id"]))
                conn.commit()
            return self.stuur_json({"ok": True})

        if methode == "GET" and pad == "/api/rapporten":
            self.eis_gebruiker()
            zoek = (params.get("zoek", [""])[0] or "").strip()
            return self.stuur_json({"rapporten": lijst_rapporten(zoek)})

        if methode == "POST" and pad == "/api/rapporten":
            self.eis_csrf()
            gebruiker = self.eis_beheerder()
            data = self.lees_body()
            invoer = (data.get("invoer") or "").strip()
            if len(invoer) < 20:
                raise Fout(400, "Beschrijf iets meer: minstens 20 tekens over wat er gebeurd is.")
            if len(invoer) > 20000:
                raise Fout(400, "De melding is te lang (maximaal 20.000 tekens).")
            brontaal = data.get("brontaal") if data.get("brontaal") in ("nl", "en") else "nl"
            try:
                rapport_data = ai_vraag(
                    invoer,
                    (data.get("verantwoordelijke") or "").strip(),
                    (data.get("event") or "").strip(),
                    (data.get("datum") or "").strip(),
                    brontaal,
                )
            except AiFout as e:
                raise Fout(502, str(e)) from None
            rapport = rapport_bewaren(
                invoer,
                (data.get("verantwoordelijke") or "").strip(),
                (data.get("event") or "").strip(),
                (data.get("datum") or "").strip(),
                brontaal,
                rapport_data,
                gebruiker,
            )
            return self.stuur_json({"rapport": rapport})

        m = re.fullmatch(r"/api/rapporten/(\d+)", pad)
        if m:
            rapport_id = int(m.group(1))
            if methode == "GET":
                self.eis_gebruiker()
                rapport = haal_rapport(rapport_id)
                if not rapport:
                    raise Fout(404, "Dat rapport bestaat niet.")
                return self.stuur_json({"rapport": rapport})
            if methode == "PUT":
                self.eis_csrf()
                self.eis_beheerder()
                data = self.lees_body()
                rapport = haal_rapport(rapport_id)
                if not rapport:
                    raise Fout(404, "Dat rapport bestaat niet.")
                md_en = data.get("md_en", rapport["md_en"])
                md_nl = data.get("md_nl", rapport["md_nl"])
                if not isinstance(md_en, str) or not isinstance(md_nl, str):
                    raise Fout(400, "Ongeldige tekst.")
                if len(md_en) > 200000 or len(md_nl) > 200000:
                    raise Fout(413, "Het rapport is te groot.")
                with _db_lock:
                    conn = db()
                    conn.execute(
                        "UPDATE rapporten SET md_en = ?, md_nl = ?, bijgewerkt = ? WHERE id = ?",
                        (md_en, md_nl, nu(), rapport_id),
                    )
                    conn.commit()
                return self.stuur_json({"rapport": haal_rapport(rapport_id)})
            if methode == "DELETE":
                self.eis_csrf()
                self.eis_beheerder()
                with _db_lock:
                    conn = db()
                    conn.execute("DELETE FROM rapporten WHERE id = ?", (rapport_id,))
                    conn.commit()
                return self.stuur_json({"ok": True})

        m = re.fullmatch(r"/api/rapporten/(\d+)/export", pad)
        if m and methode == "GET":
            self.eis_gebruiker()
            rapport = haal_rapport(int(m.group(1)))
            if not rapport:
                raise Fout(404, "Dat rapport bestaat niet.")
            taal = params.get("taal", ["beide"])[0]
            if taal not in ("en", "nl", "beide"):
                taal = "beide"
            tekst = export_tekst(rapport, taal)
            bestandsnaam = f"{rapport['nummer']}-{taal}.md"
            return self.stuur_tekst(
                tekst,
                content_type="text/markdown; charset=utf-8",
                extra_headers={"Content-Disposition": f'attachment; filename="{bestandsnaam}"'},
            )

        if methode == "GET" and pad == "/api/instellingen":
            self.eis_beheerder()
            inst = instellingen()
            sleutel = inst.get("ai_sleutel") or ""
            return self.stuur_json({
                "ai_model": inst.get("ai_model"),
                "ai_base": inst.get("ai_base"),
                "brontaal": inst.get("brontaal"),
                "ai_sleutel_gezet": bool(sleutel),
                "ai_sleutel_hint": ("…" + sleutel[-4:]) if len(sleutel) >= 8 else "",
            })

        if methode == "PUT" and pad == "/api/instellingen":
            self.eis_csrf()
            self.eis_beheerder()
            data = self.lees_body()
            if "ai_sleutel" in data:
                sleutel = (data.get("ai_sleutel") or "").strip()
                if sleutel and len(sleutel) < 10:
                    raise Fout(400, "Die sleutel lijkt te kort.")
                instelling_zet("ai_sleutel", sleutel)
            if "ai_model" in data:
                model = (data.get("ai_model") or "").strip()
                if not model:
                    raise Fout(400, "Vul een modelnaam in.")
                instelling_zet("ai_model", model)
            if "ai_base" in data:
                base = (data.get("ai_base") or "").strip()
                lokaal = base.startswith(("http://127.0.0.1", "http://localhost"))
                if base and not (base.startswith("https://") or lokaal):
                    raise Fout(400, "Het adres moet met https:// beginnen (of http://127.0.0.1 voor een lokale dienst).")
                instelling_zet("ai_base", base or STANDAARD_AI_BASE)
            if "brontaal" in data:
                instelling_zet("brontaal", "en" if data["brontaal"] == "en" else "nl")
            return self.stuur_json({"ok": True})

        if methode == "POST" and pad == "/api/ai/test":
            self.eis_csrf()
            self.eis_beheerder()
            try:
                ai_vraag(
                    "Testbericht: tijdens de uitzending viel het commentaarkanaal weg. De encoder bij de "
                    "leverancier stond op stil. Om 12:00:05 is het kanaal hersteld en is de uitzending "
                    "doorgegaan.",
                    "Leverancier encoder",
                    "Testuitzending",
                    datetime.now().strftime("%d-%m-%Y %H:%M"),
                    "nl",
                )
            except AiFout as e:
                raise Fout(502, str(e)) from None
            return self.stuur_json({"ok": True, "melding": "De AI antwoordt en levert een rapport in twee talen."})

        if methode == "GET" and pad == "/":
            return self.stuur_bestand(WEB_DIR / "index.html", "text/html; charset=utf-8", no_cache=True)

        if methode == "GET":
            return self.stuur_bestand_veilig(pad)

        raise Fout(404, "Onbekend adres.")

    # ---- statische bestanden ----------------------------------------------
    TOEGESTAAN = {".html", ".css", ".js", ".svg", ".png", ".webmanifest", ".ico", ".json", ".woff2"}

    def stuur_bestand(self, pad: Path, content_type: str, no_cache: bool = False):
        if not pad.is_file():
            raise Fout(404, "Niet gevonden.")
        lijf = pad.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(lijf)))
        self.send_header("Cache-Control", "no-cache" if no_cache else "public, max-age=3600")
        self.end_headers()
        self.wfile.write(lijf)

    def stuur_bestand_veilig(self, pad: str):
        rel = urllib.parse.unquote(pad).lstrip("/")
        doel = (WEB_DIR / rel).resolve()
        if not str(doel).startswith(str(WEB_DIR.resolve()) + os.sep):
            raise Fout(404, "Niet gevonden.")
        if doel.suffix.lower() not in self.TOEGESTAAN:
            raise Fout(404, "Niet gevonden.")
        types = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "text/javascript; charset=utf-8",
            ".svg": "image/svg+xml",
            ".png": "image/png",
            ".webmanifest": "application/manifest+json",
            ".ico": "image/x-icon",
            ".json": "application/json",
            ".woff2": "font/woff2",
        }
        self.stuur_bestand(doel, types.get(doel.suffix.lower(), "application/octet-stream"))


def start(poort: int = POORT, host: str = HOST, data_dir: str | None = None):
    global DATA_DIR, DB_PAD, _db, VERSIE
    if data_dir:
        DATA_DIR = Path(data_dir)
        DB_PAD = DATA_DIR / "incidentrapport.db"
        _db = None
    print(f"Incidentrapport {VERSIE} — http://{host}:{poort}  (data: {DATA_DIR})", flush=True)
    server = ThreadingHTTPServer((host, poort), Handler)
    server.daemon_threads = True
    return server


def main():
    parser = argparse.ArgumentParser(description="Incidentrapport — tweetalige incidentverslagen")
    parser.add_argument("--poort", type=int, default=POORT)
    parser.add_argument("--host", default=HOST)
    parser.add_argument("--data", default=None, help="map voor de database")
    args = parser.parse_args()
    if args.data:
        os.environ["INCIDENT_DATA"] = args.data
    server = start(args.poort, args.host, args.data)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nGestopt.")


if __name__ == "__main__":
    main()
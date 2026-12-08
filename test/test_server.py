#!/usr/bin/env python3
"""Tests voor Incidentrapport — stdlib alleen, met een nagebootste AI-dienst."""

import http.client
import importlib.util
import json
import os
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

RAPPORT = {
    "en": {
        "titel": "No IS on EURO 2028 draw, English mix doubled to IS pair",
        "tekst": "## Incident Description\n\n• English mix was booked on tracks 1&2 and Int Sound on 3&4 for the UEFA EURO 2028 draw.\n\n"
                 "• Bangor MCR confirmed only audio on pair one, and was not sure whether it carried English commentary or IS only.\n\n"
                 "• At 17:05:40 LiveCenter doubled the incoming English mix to the IS pair of CCP.\n\n"
                 "• Responsible: Bangor MCR – delivered audio on pair one only, without clean IS.",
    },
    "nl": {
        "titel": "Geen IS bij EURO 2028-loting, Engelse mix gedubbeld naar IS-pair",
        "tekst": "## Incident omschrijving\n\n• Voor de UEFA EURO 2028-loting was Engels mix op spoor 1&2 geboekt en Int Sound op 3&4.\n\n"
                 "• Bangor MCR bevestigde alleen audio op pair één te leveren, en wist niet of daar Engelse commentaar of alleen IS op zat.\n\n"
                 "• Om 17:05:40 heeft LiveCenter de inkomende Engelse mix gedubbeld naar de IS-pair van CCP.\n\n"
                 "• Verantwoordelijk: Bangor MCR – leverde alleen audio op pair één, zonder schone IS.",
    },
}


class FakeAi(BaseHTTPRequestHandler):
    calls = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        lengte = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(lengte).decode()
        FakeAi.calls.append({"auth": self.headers.get("Authorization"), "body": json.loads(body)})
        inhoud = json.dumps(RAPPORT)
        lijf = json.dumps({"choices": [{"message": {"content": inhoud}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(lijf)))
        self.end_headers()
        self.wfile.write(lijf)


class Client:
    def __init__(self, poort):
        self.poort = poort
        self.koekje = None

    def vraag(self, methode, pad, body=None, csrf=True, koekje=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.poort, timeout=30)
        kop = {}
        if csrf:
            kop["X-Incidentrapport"] = "1"
        if body is not None:
            kop["Content-Type"] = "application/json"
        gekozen = koekje if koekje is not None else self.koekje
        if gekozen:
            kop["Cookie"] = gekozen
        conn.request(methode, pad, body=None if body is None else json.dumps(body), headers=kop)
        antwoord = conn.getresponse()
        ruw = antwoord.read()
        set_cookie = antwoord.getheader("Set-Cookie")
        if set_cookie and "ir_sessie=" in set_cookie:
            waarde = set_cookie.split("ir_sessie=", 1)[1].split(";", 1)[0]
            if waarde:
                self.koekje = f"ir_sessie={waarde}"
        conn.close()
        try:
            data = json.loads(ruw.decode())
        except ValueError:
            data = ruw.decode()
        return antwoord.status, data, dict(antwoord.getheaders())


class IncidentrapportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.ai = ThreadingHTTPServer(("127.0.0.1", 0), FakeAi)
        cls.ai.daemon_threads = True
        threading.Thread(target=cls.ai.serve_forever, daemon=True).start()
        ai_base = f"http://127.0.0.1:{cls.ai.server_address[1]}/v1"

        os.environ["INCIDENT_DATA"] = cls.tmp.name
        spec = importlib.util.spec_from_file_location("ir_server", ROOT / "engine" / "server.py")
        cls.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.mod)
        cls.server = cls.mod.start(0, "127.0.0.1", cls.tmp.name)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.poort = cls.server.server_address[1]

        cls.beheerder = Client(cls.poort)
        status, data, _ = cls.beheerder.vraag("POST", "/api/account", {"naam": "Tom", "wachtwoord": "geheim1234"})
        assert status == 200, data
        cls.koekje_beheerder = cls.beheerder.koekje

        status, data, _ = cls.beheerder.vraag("PUT", "/api/instellingen", {
            "ai_sleutel": "sk-or-v1-testtesttesttest",
            "ai_model": "test/model",
            "ai_base": ai_base,
            "brontaal": "nl",
        })
        assert status == 200, data

        # tweede gebruiker met alleen kijkrechten, direct in de database
        zout, digest = cls.mod.wachtwoord_hash("kijker1234")
        conn = cls.mod.db()
        conn.execute("INSERT INTO gebruikers (naam, rol, zout, hash, aangemaakt) VALUES (?,?,?,?,?)",
                     ("Kijker", "kijker", zout, digest, cls.mod.nu()))
        conn.commit()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.ai.shutdown()
        cls.tmp.cleanup()

    # ── basis ───────────────────────────────────────────────────────────
    def test_health(self):
        status, data, _ = Client(self.poort).vraag("GET", "/health", csrf=False)
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertTrue(data["versie"])

    def test_eerste_account_is_beheerder(self):
        status, data, _ = Client(self.poort).vraag("GET", "/api/status", csrf=False)
        self.assertEqual(status, 200)
        self.assertFalse(data["eerste_gebruiker"])
        self.assertTrue(data["ai_klaar"])

    def test_tweede_account_geweigerd(self):
        c = Client(self.poort)
        status, data, _ = c.vraag("POST", "/api/account", {"naam": "Indringer", "wachtwoord": "geheim1234"})
        self.assertEqual(status, 403)

    def test_login_fout_wachtwoord(self):
        c = Client(self.poort)
        status, data, _ = c.vraag("POST", "/api/login", {"naam": "Tom", "wachtwoord": "verkeerd"})
        self.assertEqual(status, 401)
        self.assertIn("klopt niet", data["fout"])

    def test_login_goed(self):
        c = Client(self.poort)
        status, data, _ = c.vraag("POST", "/api/login", {"naam": "Tom", "wachtwoord": "geheim1234"})
        self.assertEqual(status, 200)
        self.assertEqual(data["gebruiker"]["rol"], "beheerder")
        self.assertIn("ir_sessie=", c.koekje)

    def test_csrf_kop_verplicht(self):
        c = Client(self.poort)
        status, _, _ = c.vraag("POST", "/api/login", {"naam": "Tom", "wachtwoord": "geheim1234"}, csrf=False)
        self.assertEqual(status, 400)

    def test_niet_ingelogd_geen_rapporten(self):
        status, data, _ = Client(self.poort).vraag("GET", "/api/rapporten", csrf=False)
        self.assertEqual(status, 401)

    def test_pad_buiten_webmap(self):
        status, _, _ = Client(self.poort).vraag("GET", "/../engine/server.py", csrf=False)
        self.assertEqual(status, 404)
        status, _, _ = Client(self.poort).vraag("GET", "/%2e%2e/engine/server.py", csrf=False)
        self.assertEqual(status, 404)

    # ── rapport ─────────────────────────────────────────────────────────
    def test_rapport_maken_engels_en_nederlands(self):
        FakeAi.calls.clear()
        c = Client(self.poort)
        c.vraag("POST", "/api/login", {"naam": "Tom", "wachtwoord": "geheim1234"})
        status, data, _ = c.vraag("POST", "/api/rapporten", {
            "invoer": "LiveCenter zag dat er geen IS binnenkwam en belde Bangor MCR. Om 17:05:40 is de Engelse mix "
                      "gedubbeld naar de IS-pair van CCP.",
            "verantwoordelijke": "Bangor MCR",
            "event": "UEFA EURO 2028 loting",
            "datum": "12-06-2026 17:05:40",
            "brontaal": "nl",
        })
        self.assertEqual(status, 200, data)
        rapport = data["rapport"]
        self.assertTrue(rapport["nummer"].startswith("IR-"))
        self.assertIn("Incident Description", rapport["md_en"])
        self.assertIn("Incident omschrijving", rapport["md_nl"])
        self.assertIn("Verantwoordelijk: Bangor MCR", rapport["md_nl"])
        # de AI kreeg de sleutel en de feiten mee
        self.assertEqual(FakeAi.calls[-1]["auth"], "Bearer sk-or-v1-testtesttesttest")
        self.assertIn("Bangor MCR", FakeAi.calls[-1]["body"]["messages"][1]["content"])
        # en de twee talen zijn echt verschillend
        self.assertNotEqual(rapport["md_en"], rapport["md_nl"])

    def test_export_bevat_beide_talen(self):
        c = Client(self.poort)
        c.vraag("POST", "/api/login", {"naam": "Tom", "wachtwoord": "geheim1234"})
        _, data, _ = c.vraag("POST", "/api/rapporten", {
            "invoer": "Tijdens de uitzending viel het commentaarkanaal weg bij de leverancier. Om 12:00:05 hersteld.",
            "verantwoordelijke": "Leverancier",
        })
        rid = data["rapport"]["id"]
        conn = http.client.HTTPConnection("127.0.0.1", self.poort, timeout=20)
        conn.request("GET", f"/api/rapporten/{rid}/export?taal=beide", headers={"Cookie": c.koekje})
        antwoord = conn.getresponse()
        tekst = antwoord.read().decode()
        conn.close()
        self.assertEqual(antwoord.status, 200)
        self.assertIn("Incident Description", tekst)
        self.assertIn("Incident omschrijving", tekst)
        self.assertIn("attachment", antwoord.getheader("Content-Disposition"))

    def test_bewerken_bewaart_tekst(self):
        c = Client(self.poort)
        c.vraag("POST", "/api/login", {"naam": "Tom", "wachtwoord": "geheim1234"})
        _, data, _ = c.vraag("POST", "/api/rapporten", {"invoer": "Er kwam geen audio binnen op spoor 3 en 4 tijdens de loting van 17:00."})
        rid = data["rapport"]["id"]
        status, data, _ = c.vraag("PUT", f"/api/rapporten/{rid}", {
            "md_en": "## Incident Description\n\n• Edited English.\n",
            "md_nl": "## Incident omschrijving\n\n• Aangepast Nederlands.\n",
        })
        self.assertEqual(status, 200)
        self.assertIn("Aangepast Nederlands", data["rapport"]["md_nl"])

    def test_te_korte_invoer(self):
        c = Client(self.poort)
        c.vraag("POST", "/api/login", {"naam": "Tom", "wachtwoord": "geheim1234"})
        status, data, _ = c.vraag("POST", "/api/rapporten", {"invoer": "kort"})
        self.assertEqual(status, 400)

    # ── rechten ─────────────────────────────────────────────────────────
    def test_kijker_mag_niet_maken_of_instellen(self):
        c = Client(self.poort)
        status, _, _ = c.vraag("POST", "/api/login", {"naam": "Kijker", "wachtwoord": "kijker1234"})
        self.assertEqual(status, 200)
        status, _, _ = c.vraag("POST", "/api/rapporten", {"invoer": "Dit is een melding van meer dan twintig tekens."})
        self.assertEqual(status, 403)
        status, _, _ = c.vraag("GET", "/api/instellingen")
        self.assertEqual(status, 403)
        status, data, _ = c.vraag("GET", "/api/rapporten")
        self.assertEqual(status, 200)

    def test_sleutel_lekt_niet(self):
        c = Client(self.poort)
        c.vraag("POST", "/api/login", {"naam": "Tom", "wachtwoord": "geheim1234"})
        status, data, _ = c.vraag("GET", "/api/instellingen")
        self.assertEqual(status, 200)
        self.assertTrue(data["ai_sleutel_gezet"])
        self.assertNotIn("sk-or-v1-testtesttesttest", json.dumps(data))
        self.assertNotIn("ai_sleutel\"", json.dumps(data))

    def test_eerste_pagina_is_html(self):
        status, tekst, koppen = Client(self.poort).vraag("GET", "/", csrf=False)
        self.assertEqual(status, 200)
        self.assertIn("Incidentrapport", tekst)
        self.assertIn("text/html", koppen["Content-Type"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
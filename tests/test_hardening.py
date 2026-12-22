"""Tests zur Härtung: Umgehen der Begrenzungen, zu große Anfragen, Missbrauch beim Import."""
import os
import stat
import threading
from types import SimpleNamespace

import pytest

from app import bodylimit, logofetch, ratelimit, routes_auth
from app.config import get_settings
from app.ratelimit import RateLimiter
from tests.conftest import EMAIL, PASSWORD, csrf_from, csrf_value, do_login_password, do_setup
from tests.test_transfer import PNG, doc, entry, import_zip, make_zip, stored_files


@pytest.fixture
def me(client, clock):
    do_setup(client, clock)
    return client


# --- Anmeldung -------------------------------------------------------------------


def test_2fa_limit_gilt_ueber_neue_sitzungen_hinweg(client, clock):
    """Wer das Passwort kennt, darf den Code nicht mit immer neuen Sitzungen durchprobieren."""
    _, codes = do_setup(client, clock)
    checked = 0
    for _ in range(4):
        client.cookies.clear()
        assert do_login_password(client).status_code == 303
        for _ in range(5):
            r = client.post("/login/2fa", data={"csrf_token": csrf_value(client), "code": "000000"})
            checked += r.status_code == 401
    assert checked == routes_auth.TWOFA_LIMIT_PER_HOUR
    assert r.status_code == 429 and "Zu viele falsche Codes" in r.text
    # Auch ein richtiger Wiederherstellungscode wird jetzt nicht mehr geprüft.
    r = client.post("/login/2fa", data={"csrf_token": csrf_value(client), "code": codes[0]})
    assert r.status_code == 429


def test_erfolgreiche_2fa_setzt_zaehler_zurueck(client, clock):
    _, codes = do_setup(client, clock)
    for code in codes[:4]:
        client.cookies.clear()
        do_login_password(client)
        for _ in range(4):
            client.post("/login/2fa", data={"csrf_token": csrf_value(client), "code": "000000"})
        r = client.post("/login/2fa", data={"csrf_token": csrf_value(client), "code": code})
        assert r.status_code == 303 and r.headers["location"] == "/"


def test_erfolgreiche_logins_verbrauchen_das_limit_pro_adresse_nicht(client, clock):
    do_setup(client, clock)
    for _ in range(routes_auth.LOGIN_LIMIT_PER_IP + 2):
        client.cookies.clear()
        assert do_login_password(client).status_code == 303


def test_gleichzeitige_versuche_kommen_nicht_am_limit_vorbei():
    limiter = RateLimiter()
    results = []
    barrier = threading.Barrier(20)

    def attempt():
        barrier.wait()
        results.append(limiter.acquire(("k", 5, 60)))

    threads = [threading.Thread(target=attempt) for _ in range(20)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count(True) == 5


def test_aufraeumen_loescht_keine_laufenden_zaehler(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(ratelimit.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(ratelimit, "_MAX_KEYS", 3)
    limiter = RateLimiter()
    limiter.add("tag", 24 * 3600)
    now[0] += 3600
    for i in range(10):
        limiter.add(f"kurz-{i}", 60)
    assert limiter.blocked("tag", 1, 24 * 3600)
    now[0] += 120
    limiter.add("neu", 60)
    assert len(limiter._events) == 2  # abgelaufene Schlüssel sind weg


@pytest.mark.parametrize("host,expected", [
    ("203.0.113.7", "203.0.113.7"),
    ("::ffff:203.0.113.7", "203.0.113.7"),
    ("2001:db8:1:2:aaaa::1", "2001:db8:1:2::/64"),
    ("2001:db8:1:2:bbbb::9", "2001:db8:1:2::/64"),
    ("testclient", "testclient"),
])
def test_ipv6_zaehlt_pro_netz(host, expected):
    assert routes_auth.client_ip(SimpleNamespace(client=SimpleNamespace(host=host))) == expected


def test_umlaute_im_csrf_feld_sind_kein_serverfehler(client):
    client.get("/login")
    r = client.post("/login", data={"csrf_token": "ü", "email": EMAIL, "password": PASSWORD})
    assert r.status_code == 403


# --- Zu große Anfragen -------------------------------------------------------------


def test_grosse_formulare_werden_abgelehnt(client, clock):
    do_setup(client, clock)
    client.cookies.clear()
    token = csrf_from(client.get("/login").text)
    big = "x" * (bodylimit.MAX_FORM_BYTES + 1)
    assert client.post("/login", data={"csrf_token": token, "email": big}).status_code == 413


def test_grosse_anfrage_ohne_laengenangabe(client, clock):
    do_setup(client, clock)
    client.cookies.clear()
    client.get("/login")

    def chunks():
        for _ in range(64):
            yield b"a=" + b"x" * 65536 + b"&"

    r = client.post("/login", content=chunks(),
                    headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code in (400, 413)


# --- Kopfzeilen, Dateirechte, interne Adressen ---------------------------------------


def test_sicherheits_kopfzeilen(client):
    headers = client.get("/login").headers
    assert headers["Cross-Origin-Opener-Policy"] == "same-origin"
    assert headers["Cross-Origin-Resource-Policy"] == "same-origin"


def test_dateien_sind_nur_fuer_die_app_lesbar(me):
    settings = get_settings()
    assert stat.S_IMODE(os.stat(settings.db_path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(settings.attachments_dir).st_mode) == 0o700


@pytest.mark.parametrize("ip", ["64:ff9b::c0a8:101", "2002:c0a8:101::1", "::c0a8:101", "::1", "192.168.1.1"])
def test_logo_abruf_sperrt_versteckte_interne_adressen(ip):
    assert logofetch._ip_allowed(ip) is False


def test_logo_abruf_erlaubt_oeffentliche_adressen():
    assert logofetch._ip_allowed("1.1.1.1") and logofetch._ip_allowed("2606:4700:4700::1111")


# --- Import ----------------------------------------------------------------------------


def test_import_legt_eine_datei_nur_einmal_an(me):
    """Ein kleines ZIP darf die Platte nicht füllen, indem es dieselbe Datei tausendfach nennt."""
    member = "attachments/0001_01.png"
    item = {"file": member, "original_name": "a.png"}
    content = make_zip(doc(*[entry(title=f"G{i}", attachments=[item] * 5) for i in range(20)]),
                       members={member: PNG})
    assert import_zip(me, content).status_code == 200
    assert len(stored_files()) == 1

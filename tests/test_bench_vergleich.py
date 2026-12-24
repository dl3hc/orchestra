"""Tests für `bench_suite.py vergleich` (tools/bench_vergleich.py); Erwartungswerte von Hand gerechnet."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import bench_vergleich as bv  # noqa: E402


def w(aufgabe, zeit=10.0, *, erster=True, ende=True, verloren=0, komp=1, gruppe="offen", stand="s1"):
    return {"aufgabe": aufgabe, "aufgabe_stand": stand, "gruppe": gruppe, "abgenommen_erster_versuch": erster,
            "abgenommen_am_ende": ende, "worker_zeit_s": zeit, "verlorene_zeit_s": verloren, "komprimierungen": komp}


def runde(*wiederholungen, **umfeld):
    return {"format": 1, "runde": "r", "umfeld": {"kontext": 65536, **umfeld}, "wiederholungen": list(wiederholungen)}


def werte(v, name):
    return next(x for x in v["aufgaben"] if x["name"] == name)["werte"]


def test_quoten_mittel_streuung_und_differenz():
    a = runde(w("x", 10.0, komp=0), w("x", 20.0, komp=1), w("x", 30.0, komp=2, erster=False, verloren=6))
    b = runde(w("x", 40.0), w("x", 40.0, ende=False, erster=False), w("x", 40.0))
    x = werte(bv.vergleiche(a, b), "x")
    assert x["abnahme_erster_versuch"]["a"] == {"wert": pytest.approx(2 / 3), "messbar": 3, "von": 3, "anzahl": 2}
    assert x["abnahme_am_ende"]["differenz"] == pytest.approx(-1 / 3)
    assert (x["worker_zeit_s"]["a"]["wert"], x["worker_zeit_s"]["differenz"]) == (20.0, 20.0)
    assert x["worker_zeit_streuung_s"]["a"]["wert"] == 10.0      # Abweichungen -10, 0, 10; Wurzel(200 / 2)
    assert x["worker_zeit_streuung_s"]["b"]["wert"] == 0.0       # gemessen null Streuung, nicht "null"
    assert x["verlorene_zeit_s"]["a"]["wert"] == 2.0
    assert x["komprimierungen_streuung"]["a"]["wert"] == 1.0


def test_nicht_messbares_ist_null_und_zaehlt_nicht_im_nenner():
    a = runde(w("x", None, komp=None, ende=None, erster=None), w("x", 8.0, komp=None))
    x = werte(bv.vergleiche(a, runde(w("x", 5.0), w("x", 5.0))), "x")
    assert x["worker_zeit_s"]["a"] == {"wert": 8.0, "messbar": 1, "von": 2}
    assert x["abnahme_am_ende"]["a"]["messbar"] == 1
    assert x["komprimierungen"]["a"]["wert"] is None and x["komprimierungen"]["differenz"] is None
    assert x["worker_zeit_streuung_s"]["a"]["wert"] is None      # nur ein Messwert


def test_gesamt_zaehlt_jede_aufgabe_gleich_und_nur_gemeinsame():
    a = runde(w("x", 10.0), w("x", 10.0), w("x", 10.0), w("y", 30.0), w("nur-a", 900.0))
    b = runde(w("x", 20.0), w("y", 50.0))
    v = bv.vergleiche(a, b)
    zeit = v["gesamt"]["worker_zeit_s"]
    assert (zeit["a"], zeit["b"], zeit["differenz"]) == (20.0, 35.0, 15.0)
    assert zeit["aufgaben"] == ["x", "y"] and zeit["ausgelassen"] == ["nur-a"]
    assert "ohne nur-a" in bv.tabelle(v) and "fehlt in B" in bv.tabelle(v)


def test_nur_einseitig_messbare_kennzahl_faellt_aus_dem_gesamtwert():
    v = bv.vergleiche(runde(w("x", komp=None), w("y", komp=2)), runde(w("x", komp=1), w("y", komp=4)))
    assert (v["gesamt"]["komprimierungen"]["a"], v["gesamt"]["komprimierungen"]["b"]) == (2.0, 4.0)
    assert v["gesamt"]["komprimierungen"]["ausgelassen"] == ["x"]
    assert v["gesamt"]["worker_zeit_s"]["ausgelassen"] == []


def test_geaenderte_aufgabe_ist_nicht_vergleichbar():
    v = bv.vergleiche(runde(w("x")), runde(w("x", stand="s2")))
    assert v["gesamt"]["worker_zeit_s"]["a"] is None
    assert "nicht vergleichbar" in bv.tabelle(v)


def test_gruppen_getrennt():
    a = runde(w("x", 10.0), w("z", 100.0, gruppe="zurueckgehalten"))
    v = bv.vergleiche(a, a)
    assert v["gruppen"]["offen"]["worker_zeit_s"]["a"] == 10.0
    assert v["gruppen"]["zurueckgehalten"]["worker_zeit_s"]["a"] == 100.0


def test_hinweise_auf_streuung_wiederholungen_und_umfeld():
    a = runde(w("x", 10.0), w("x", 20.0), w("x", 30.0))
    b = runde(w("x", 15.0), w("x", 25.0), w("x", 35.0), kontext=32768)
    text = bv.tabelle(bv.vergleiche(a, b))
    assert "kleiner als die Streuung" in text and "weniger als" not in text
    assert "kontext: A 65536 | B 32768" in text
    assert "weniger als 3 Wiederholungen" in bv.tabelle(bv.vergleiche(runde(w("x")), runde(w("x"))))


def cli(*args):
    return subprocess.run([sys.executable, str(TOOLS / "bench_suite.py"), "vergleich", *map(str, args)],
                          capture_output=True, text=True)


def test_befehl_mit_ordner_und_datei(tmp_path):
    (tmp_path / "ergebnis.json").write_text(json.dumps(runde(w("x", komp=None))), encoding="utf-8")
    r = cli(tmp_path, tmp_path / "ergebnis.json")
    assert r.returncode == 0 and "null" in r.stdout, r.stderr
    r = cli(tmp_path, tmp_path, "--json")
    assert json.loads(r.stdout)["gesamt"]["komprimierungen"]["a"] is None


@pytest.mark.parametrize("inhalt", ["{kaputt", "[]", '{"format": 99}',
                                    '{"format": 1, "umfeld": {}, "wiederholungen": [{}]}'])
def test_fremde_eingabe_ist_ein_fehler(tmp_path, inhalt):
    (tmp_path / "ergebnis.json").write_text(inhalt, encoding="utf-8")
    r = cli(tmp_path, tmp_path)
    assert r.returncode == 1 and r.stderr.startswith("FEHLER") and "Traceback" not in r.stderr

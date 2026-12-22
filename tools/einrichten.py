#!/usr/bin/env python3
"""Einrichtung der Orchestra-Nutzerkonfiguration (`orchestra init`).

`orchestra init [--yes] [--profil klein|mittel|groß]` stellt höchstens fünf Fragen (je eine mit
Vorschlag; Enter übernimmt den Vorschlag) und schreibt ~/.config/orchestra/config.toml:
Ollama-Adresse, Worker-Modell, Memory-Adresse oder none, Such-Adresse oder none, Betriebsart.

Die Vorschläge kommen aus der Erkennung: vorhandene Einstellungen (konfig.lade()), erreichbare
Dienste, Modelle auf dem Ollama-Server (/api/tags), num_ctx der Modellvariante (/api/show),
Grafikspeicher über nvidia-smi (nur wenn der Ollama-Server auf diesem Rechner läuft) und Herdr
im PATH. Ohne Terminal (stdin kein TTY) oder mit --yes werden keine Fragen gestellt.

Profile setzen nur den Kontext und wählen ein passendes vorhandenes Modell:
    klein 32768 — nicht gemessen;  mittel 65536 — gemessen (Grafikkarte mit 24 GB);
    groß 131072 — nicht gemessen.
Gibt es für das Profil keine Variante mit passendem num_ctx, bricht das Werkzeug ab, schreibt
nichts und nennt den Befehl, mit dem sich die Variante anlegen lässt.

Nur Python-Standardbibliothek; aus tools/konfig.py werden importiert:
SCHEMA, lade, nutzer_config_pfad, _ollama_request, _num_ctx_der_variante.
"""
import datetime
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

from konfig import ENV_DATEI, NUTZER_CONFIG, SCHEMA, lade, nutzer_config_pfad, _ollama_request, _num_ctx_der_variante

ZEITLIMIT = 3.0  # Sekunden je Dienste-Abfrage
STANDARD_OLLAMA = "http://127.0.0.1:11434"

# Profil → Kontextgröße. Nur "mittel" ist gemessen (Grafikkarte mit 24 GB); klein und groß
# werden in Ausgabe und Hilfe als "nicht gemessen" bezeichnet.
PROFIL_KONTEXT = {"klein": 32768, "mittel": 65536, "groß": 131072}
PROFIL_ALIAS = {"klein": "klein", "mittel": "mittel", "gross": "groß", "groß": "groß"}
MODI = ("sparsam", "ausgewogen", "schnell")
MODI_ERKLAERUNG = {
    "sparsam": "schont das Kontingent, der Master wartet auf die Worker",
    "ausgewogen": "der Master nutzt Wartezeiten, mit Budget",
    "schnell": "der Master übernimmt, was andere Schritte aufhält, und verbraucht mehr",
}

# Kurze deutsche Beschreibung je Schlüssel (für Kommentare in der erzeugten Datei).
BESCHREIBUNG = {
    "master.backend": "Backend, das den Master steuert",
    "master.model": "Modell des Masters",
    "master.budget_tokens": "Neue Token, die der Master je Auftrag liest (Startwert, noch nicht gemessen)",
    "master.max_output": "Zeichen je Befehlsausgabe des Masters (Startwert, noch nicht gemessen)",
    "master.mode": "Betriebsart des Masters: sparsam, ausgewogen oder schnell",
    "workers.max_parallel": "Anzahl parallel laufender Worker",
    "workers.model": "Modell der Worker",
    "workers.context": "Kontextfenster der Worker; muss zu num_ctx der gewählten Variante passen",
    "workers.max_compactions": "Maximale Zahl Komprimierungen je Worker",
    "workers.timeout_minutes": "Zeitlimit je Worker in Minuten",
    "workers.roles.coder.model": "Modell der Rolle coder; ohne Eintrag erbt sie workers.model",
    "workers.roles.worker.model": "Modell der Rolle worker; ohne Eintrag erbt sie workers.model",
    "workers.roles.researcher.model": "Modell der Rolle researcher; ohne Eintrag erbt sie workers.model",
    "services.ollama": "Adresse des Ollama-Servers",
    "services.memory": "Adresse des Memory-Dienstes oder \"none\"",
    "services.search": "Adresse der Websuche oder \"none\"",
    "ui.herdr": "Herdr-Nutzung: auto (zur Laufzeit prüfen) oder none",
}


# ---------------------------------------------------------------------------
# austauschbare Bausteine (Tests ersetzen sie)
# ---------------------------------------------------------------------------

def ist_tty():
    """True, wenn stdin ein Terminal ist (dann dürfen Fragen gestellt werden)."""
    isatty = getattr(sys.stdin, "isatty", None)
    try:
        return bool(isatty()) if callable(isatty) else False
    except (OSError, ValueError):
        return False


def lies_eingabe(text):
    """Fragt `text` am Terminal ab; gibt den gestrippten Text oder None (Enter/EOF) zurück."""
    try:
        antwort = input(text)
    except EOFError:
        return None
    antwort = antwort.strip()
    return antwort or None


def grafikspeicher_mib():
    """Gesamter Grafikspeicher in MiB über nvidia-smi; None, wenn der Befehl fehlt oder Unsinn liefert."""
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=ZEITLIMIT,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    werte = []
    for zeile in result.stdout.splitlines():
        feld = zeile.strip()
        if feld.isdigit():
            werte.append(int(feld))
    return sum(werte) if werte else None


def herdr_im_pfad():
    return shutil.which("herdr") is not None


# ---------------------------------------------------------------------------
# Erkennung
# ---------------------------------------------------------------------------

class Erkennung:
    """Ergebnis der Erkennung: was erreichbar ist und welche Vorschläge daraus folgen."""

    def __init__(self):
        self.ollama_base = STANDARD_OLLAMA   # besserer Vorschlag für die Ollama-Adresse
        self.ollama_erreichbar = False
        self.modele = []                     # Namen von /api/tags
        self.varianten = []                   # [(modellname, num_ctx oder None)]
        self.memory_vorschlag = "none"
        self.such_vorschlag = "none"
        self.herdr = False
        self.grafik_mib = None                # nur gesetzt, wenn der Ollama-Server lokal läuft
        self.server_lokal = False
        self.meldungen = []                   # deutschsprachige Hinweise zur Erkennung


def _adresse_ist_lokal(base):
    """True, wenn die Adresse auf diesen Rechner zeigt (nicht auf einen anderen Rechner)."""
    try:
        host = urllib.parse.urlparse(base).hostname or ""
    except ValueError:
        return False
    return host in ("127.0.0.1", "localhost", "::1", "")


def _erreichbar(adresse, zeitlimit=ZEITLIMIT):
    """Ob unter der Adresse ein Dienst antwortet. Ein HTTP-Fehler (405 etc.) zählt als erreichbar."""
    try:
        with urllib.request.urlopen(urllib.request.Request(adresse), timeout=zeitlimit):
            return True
    except urllib.error.HTTPError:
        return True  # Der Server lebt, wenn auch die Anfrage falsch war.
    except (urllib.error.URLError, OSError, ValueError):
        return False


def erkenne(alt_werte, zeitlimit=ZEITLIMIT):
    """Vorschläge und Hinweise aus vorhandenen Einstellungen und erreichbaren Diensten sammeln."""
    erk = Erkennung()
    base = alt_werte.get("services.ollama")
    if isinstance(base, str) and base.startswith(("http://", "https://")):
        erk.ollama_base = base
    erk.server_lokal = _adresse_ist_lokal(erk.ollama_base)

    # Ollama-Server: Modelleliste (/api/tags) und num_ctx je Variante (/api/show).
    # Der lokale Grafikspeicher zählt nur, wenn der Ollama-Server auf diesem Rechner läuft.
    if erk.server_lokal:
        erk.grafik_mib = grafikspeicher_mib()
    if erk.grafik_mib is None and erk.server_lokal:
        erk.meldungen.append("Grafikspeicher: unbekannt (nvidia-smi fehlt oder nicht ausgewertet).")
    try:
        tags = _ollama_request(erk.ollama_base, "/api/tags", None, zeitlimit)
        erk.modele = [m.get("name") for m in tags.get("models", []) if isinstance(m, dict) and m.get("name")]
        erk.ollama_erreichbar = True
    except (urllib.error.URLError, OSError, ValueError) as exc:
        erk.meldungen.append(
            f"Ollama unter {erk.ollama_base} nicht erreichbar ({exc}); "
            f"bisherige Adresse und bisheriges Modell ({alt_werte.get('workers.model')}) werden behalten.")

    if erk.ollama_erreichbar:
        for name in erk.modele:
            try:
                show = _ollama_request(erk.ollama_base, "/api/show", {"name": name}, zeitlimit)
                erk.varianten.append((name, _num_ctx_der_variante(show)))
            except (urllib.error.URLError, OSError, ValueError) as exc:
                erk.meldungen.append(f"Ollama {erk.ollama_base}: num_ctx für {name!r} nicht abfragbar ({exc}).")
                erk.varianten.append((name, None))

    # Memory und Suche: bisherige Adresse nur als Vorschlag, wenn erreichbar; sonst "none"
    for schlüssel, feld in (("services.memory", "memory_vorschlag"), ("services.search", "such_vorschlag")):
        wert = alt_werte.get(schlüssel)
        if isinstance(wert, str) and wert.startswith(("http://", "https://")):
            if _erreichbar(wert, zeitlimit):
                setattr(erk, feld, wert)
            else:
                setattr(erk, feld, "none")
                erk.meldungen.append(f"{schlüssel}: Dienst unter {wert} nicht erreichbar; Vorschlag: \"none\".")
        else:
            setattr(erk, feld, "none")

    erk.herdr = herdr_im_pfad()
    if not erk.server_lokal:
        erk.meldungen.append(
            "Der Ollama-Server zeigt nicht auf diesen Rechner; der lokale Grafikspeicher "
            "sagt darüber nichts aus und wird nicht als Grundlage genannt.")
    return erk


# ---------------------------------------------------------------------------
# TOML erzeugen
# ---------------------------------------------------------------------------

def _toml_wert(wert):
    """TOML-Darstellung eines Werts. Strings als JSON-escaped basic string (gleiches Muster wie konfig.py)."""
    if isinstance(wert, str):
        return json.dumps(wert, ensure_ascii=False)
    return str(wert)


def erzeuge_toml(werte, profil, ziel):
    """Text der Nutzer-config.toml: alle Schlüssel, deutscher Kommentar, Standardwerte auskommentiert."""
    gemessen = "gemessen (Grafikkarte mit 24 GB)" if profil == "mittel" else "nicht gemessen"
    kopf = [
        "# Orchestra — Nutzer-Konfiguration.",
        f"# Erzeugt von `orchestra init` am {datetime.date.today().isoformat()} "
        f"(Profil: {profil}, Kontext {ziel} — {gemessen}).",
        "# Aktiv gesetzte Werte weichen vom Standard ab; Standardwerte stehen auskommentiert da.",
    ]
    zeilen = list(kopf)
    abschnitt = None
    for name in SCHEMA:
        gruppe, _, kurz = name.rpartition(".")
        standard, wert = SCHEMA[name].standard, werte.get(name)
        if gruppe != abschnitt:
            abschnitt = gruppe
            zeilen += ["", f"[{gruppe}]"]
        zeilen.append(f"# {BESCHREIBUNG.get(name, name)}")
        if standard is None and wert is None:
            zeilen.append(f"# {kurz} = {_toml_wert(SCHEMA['workers.model'].standard)}")
        elif wert == standard:
            zeilen.append(f"# {kurz} = {_toml_wert(standard)}")
        else:
            zeilen.append(f"{kurz} = {_toml_wert(wert)}")
    zeilen.append("")
    return "\n".join(zeilen)


def schreibe_config(pfad, text):
    """Text nach pfad schreiben; die bisherige Datei bleibt als .bak-<n> liegen, ohne ältere zu überschreiben.

    Rückgabe: Pfad der Sicherung oder None (Datei neu angelegt oder Inhalt unverändert).
    """
    sicherung = None
    if os.path.exists(pfad):
        with open(pfad, encoding="utf-8") as fh:
            if fh.read() == text:
                return None  # nichts zu tun
        n = 1
        while os.path.exists(f"{pfad}.bak-{n}"):
            n += 1
        sicherung = f"{pfad}.bak-{n}"
        os.replace(pfad, sicherung)
    else:
        os.makedirs(os.path.dirname(pfad), exist_ok=True)
    with open(pfad + ".neu", "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(pfad + ".neu", pfad)
    return sicherung


# ---------------------------------------------------------------------------
# Kommandozeile
# ---------------------------------------------------------------------------

def _verwende():
    usage = [
        "usage: orchestra init [--yes] [--profil klein|mittel|groß]",
        "",
        "Schreibt die Nutzer-Konfiguration (Pfad: nutzer_config_pfad(), meist",
        "~/.config/orchestra/config.toml) und fragt höchstens fünf Dinge mit Vorschlag:",
        "Ollama-Adresse, Worker-Modell, Memory-Adresse oder none, Such-Adresse oder none,",
        "Betriebsart. Enter übernimmt immer den vorgeschlagenen Wert.",
        "",
        "  --yes                 keine Fragen, alle Vorschläge übernehmen (auch ohne Terminal)",
        "  --profil klein        Kontext 32768 — nicht gemessen",
        "            mittel      Kontext 65536 — gemessen (Grafikkarte mit 24 GB) [Standard]",
        "            groß        Kontext 131072 — nicht gemessen",
        "",
        "Ohne Terminal werden keine Fragen gestellt; eine vorhandene config.toml wird",
        "nur mit --yes ersetzt (Sicherung als .bak-<n>).",
    ]
    print("\n".join(usage), file=sys.stderr)


def _parse(argv):
    """Kommandozeile auswerten. Rückgabe (yes, profil); ValueError bei unbekannten Argumenten."""
    yes = False
    profil = "mittel"
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--yes":
            yes = True
        elif arg == "--profil":
            i += 1
            if i >= len(argv):
                raise ValueError("--profil erwartet einen Wert (klein|mittel|groß)")
            profil = PROFIL_ALIAS.get(argv[i])
            if profil is None:
                raise ValueError(f"unbekanntes Profil {argv[i]!r}; erlaubt: klein, mittel, groß")
        elif arg.startswith("--profil="):
            profil = PROFIL_ALIAS.get(arg[len("--profil="):])
            if profil is None:
                raise ValueError(f"unbekanntes Profil {arg[len('--profil='):]!r}; erlaubt: klein, mittel, groß")
        elif arg in ("--hilfe", "--help", "-h"):
            raise SystemExit(0)
        else:
            raise ValueError(f"unbekanntes Argument {arg!r}")
        i += 1
    return yes, profil


def _frage_vorschlag(text, vorschlag):
    """Eine Frage mit Vorschlag stellen; Enter/leere Antwort übernimmt den Vorschlag."""
    antwort = lies_eingabe(f"{text} [Vorschlag: {vorschlag}]: ")
    return vorschlag if antwort is None else antwort


def _pruefe_adresse_eingabe(antwort, vorschlag, erlaube_none=False):
    """Eingabe prüfen: gültig übernehmen, sonst mit Hinweis den Vorschlag nehmen."""
    if antwort is None:
        return vorschlag
    ok = antwort.startswith(("http://", "https://")) or (erlaube_none and antwort == "none")
    if ok:
        return antwort
    print(f"Hinweis: {antwort!r} ist keine gültige Adresse; Vorschlag {vorschlag!r} übernommen.", file=sys.stderr)
    return vorschlag


def main(argv=None, env=None):
    """Kommandozeile: orchestra init [--yes] [--profil klein|mittel|groß]. Rückgabe: Exit-Code."""
    argv = sys.argv[1:] if argv is None else list(argv)
    env = os.environ if env is None else env
    try:
        yes, profil = _parse(argv)
    except ValueError as exc:
        print(f"FEHLER: {exc}", file=sys.stderr)
        _verwende()
        return 1
    except SystemExit:
        _verwende()
        return 0

    try:
        return _einrichten(yes, profil, env)
    except KeyboardInterrupt:
        print("Abgebrochen — nichts geändert.", file=sys.stderr)
        return 130


def _einrichten(yes, profil, env):
    ziel = PROFIL_KONTEXT[profil]
    alt = lade(projekt=None, env=env)
    fragen = ist_tty() and not yes

    # Vorhandene Datei ersetzen? Vorher fragen, damit bei „Nein" keine Frage gestellt wird.
    # Im Terminal nachfragen (Vorgabe nein), ohne Terminal nur mit --yes.
    pfad = nutzer_config_pfad(env)
    if os.path.exists(pfad):
        if not yes:
            if not ist_tty():
                print(f"FEHLER: {pfad} existiert bereits; ersetzen nur mit --yes.", file=sys.stderr)
                return 1
            antwort = lies_eingabe(f"{pfad} existiert bereits. Ersetzen? [Nein/ja]: ")
            if antwort is None or antwort.lower() not in ("j", "ja", "yes", "y"):
                print("Unverändert gelassen — nichts geschrieben.")
                return 0

    # Ollama-Adresse zuerst: Modelle und Kontext müssen vom gewählten Server kommen.
    if fragen:
        bisher = alt.werte["services.ollama"]
        alt.werte["services.ollama"] = _pruefe_adresse_eingabe(_frage_vorschlag("Ollama-Adresse", bisher), bisher)

    erk = erkenne(alt.werte)

    # Erkennung zusammenfassen
    if erk.ollama_erreichbar:
        print(f"Ollama erreichbar unter {erk.ollama_base}; Modelle: {', '.join(erk.modele) or '(keine)'}.")
    for meldung in erk.meldungen:
        print(f"Hinweis: {meldung}")
    if erk.server_lokal:
        grafik = f"{erk.grafik_mib} MiB" if erk.grafik_mib is not None else "unbekannt"
        print(f"Grafikspeicher (dieser Rechner): {grafik}.")
    print(f"Herdr im PATH: {'ja' if erk.herdr else 'nein'}.")
    gemessen = "gemessen (Grafikkarte mit 24 GB)" if profil == "mittel" else "nicht gemessen"
    print(f"Profil {profil}: Kontext {ziel} — {gemessen}.")

    # Worker-Modell und Kontext bestimmen
    modell = alt.werte["workers.model"]  # bisheriges Modell als Vorschlag/Fallback
    kontext = ziel
    if erk.ollama_erreichbar:
        passend = [name for name, ctx in erk.varianten if ctx == ziel]
        if not passend:
            _melde_keine_variante(erk, profil, ziel, alt.werte)
            return 1
        if modell.removeprefix("ollama/") not in passend:   # ein passendes bisheriges Modell behalten
            modell = f"ollama/{passend[0]}"
        vorschlag_modell = modell
    else:
        vorschlag_modell = modell
        print("Ollama nicht erreichbar: bisheriges Modell wird behalten; num_ctx der Variante "
              "konnte nicht geprüft werden.")

    # Worker-Modell: wenn der Nutzer ein Modell tippt, dessen num_ctx != Profil-Kontext,
    # wird der Kontext an die Variante angepasst (Invarianten der erzeugten Datei wahren).
    if fragen:
        eingabe = _frage_vorschlag("Modell der Worker (ollama/<name>)", vorschlag_modell)
        if eingabe:
            modell = eingabe if "/" in eingabe else f"ollama/{eingabe}"
            if erk.ollama_erreichbar and modell.startswith("ollama/"):
                kurz = modell[len("ollama/"):]
                ctx = _num_ctx_von_variante(erk, kurz)
                if ctx is not None and ctx != ziel:
                    kontext = ctx
                    print(f"Hinweis: Kontext auf num_ctx={ctx} der Variante {kurz!r} angepasst.")
    workers_model_final = modell

    # Memory und Suche
    memory = erk.memory_vorschlag
    suche = erk.such_vorschlag
    if fragen:
        memory = _pruefe_adresse_eingabe(_frage_vorschlag('Memory-Adresse oder "none"', memory), memory, erlaube_none=True)
        suche = _pruefe_adresse_eingabe(_frage_vorschlag('Such-Adresse oder "none"', suche), suche, erlaube_none=True)

    # Betriebsart
    mode = alt.werte["master.mode"]
    if not (isinstance(mode, str) and mode in MODI):
        mode = "ausgewogen"
    if fragen:
        optionen = ", ".join(f"{m} ({MODI_ERKLAERUNG[m]})" for m in MODI)
        eingabe = _frage_vorschlag(f"Betriebsart — {optionen}", mode)
        if eingabe in MODI:
            mode = eingabe
        elif eingabe is not None:
            print(f"Hinweis: {eingabe!r} ist keine Betriebsart ({', '.join(MODI)}); Vorschlag {mode!r} übernommen.",
                  file=sys.stderr)

    # ui.herdr: "none" nur als aktive Abweichung, wenn Herdr nicht im PATH ist.
    herdr = "none" if not erk.herdr else "auto"

    # Eigene Einstellungen aus config.toml und orchestra.env bleiben, soweit die Einrichtung sie nicht neu bestimmt.
    werte = {name: alt.werte[name] if alt.herkunft[name] in (NUTZER_CONFIG, ENV_DATEI) else sch.standard
             for name, sch in SCHEMA.items()}
    werte.update({
        "services.ollama": erk.ollama_base,
        "workers.model": workers_model_final,
        "workers.context": kontext,
        "services.memory": memory,
        "services.search": suche,
        "master.mode": mode,
        "ui.herdr": herdr,
    })

    text = erzeuge_toml(werte, profil, ziel)
    sicherung = schreibe_config(pfad, text)

    # Erzeugte Datei muss von konfig.lade() ohne Fehler lesbar sein.
    nach = lade(projekt=None, env=env)
    fehler = [m["text"] for m in nach.fehler]
    if fehler:
        for fehlermeldung in fehler:
            print(f"FEHLER: {fehlermeldung}", file=sys.stderr)
        print(f"{pfad} wurde geschrieben, ist aber fehlerhaft — siehe oben.", file=sys.stderr)
        return 1

    print(f"Konfiguration geschrieben: {pfad}")
    if sicherung:
        print(f"Vorherige Fassung gesichert als: {sicherung}")
    print("Nächste Schritte:")
    print("  orchestra config check")
    print("  orchestra config apply")
    return 0


def _num_ctx_von_variante(erk, kurz):
    """num_ctx einer Modellvariante aus der Erkennung; None, wenn unbekannt/nicht auf dem Server."""
    for name, ctx in erk.varianten:
        if name == kurz or (":" not in kurz and name == f"{kurz}:latest"):
            return ctx
    return None


def _melde_keine_variante(erk, profil, ziel, alt_werte):
    """Abbrechen, wenn es für das Profil keine Variante mit passendem num_ctx gibt; Befehl nennen."""
    basis = str(alt_werte.get("workers.model") or "qwen4:latest")
    if basis.startswith("ollama/"):
        basis = basis[len("ollama/"):]
    basis_ohne_tag = basis.split(":")[0]
    neu = f"{basis_ohne_tag}-ctx{ziel}"
    print(f"FEHLER: Auf {erk.ollama_base} gibt es keine Variante mit num_ctx={ziel} "
          f"(Profil {profil}); nichts geschrieben.", file=sys.stderr)
    print("So legst du eine an:", file=sys.stderr)
    print(f"  printf 'FROM {basis}\\nPARAMETER num_ctx {ziel}\\n' > Modelfile "
          f"&& ollama create {neu} -f Modelfile", file=sys.stderr)
    print(f"Danach orchestra init erneut aufrufen; die neue Variante {neu!r} steht dann als Vorschlag bereit.",
          file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
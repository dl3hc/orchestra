#!/usr/bin/env python3
"""Zentrale Konfiguration für die Agent-Orchestrierung (ohne Anbindung — Auftrag t4a-konfig).

Ein einziger Ort für alle Bedien-Parameter: Anzahl der Worker, Modelle für Master und Worker,
Kontextgröße, Komprimierungsgrenzen, Dienste-Adressen und UI-Schalter. Andere Werkzeuge
importieren dieses Modul und rufen `lade(projekt=None, env=None)` auf.

Schlüssel (geflacht mit Punkten) und Standardwerte:
    master.backend            = "claude-code"
    master.model              = "default"
    master.mode               = "ausgewogen"   (sparsam | ausgewogen | schnell)
    master.budget_tokens      = 30000    (neue Token, die der Master in der Betriebsart ausgewogen je Auftrag liest)
    master.max_output         = 12000    (Zeichen je Befehlsausgabe des Masters)
    workers.max_parallel      = 1
    workers.model             = "ollama/qwen4_64k:latest"
    workers.context           = 65536
    workers.max_compactions   = 3
    workers.timeout_minutes   = 60
    workers.roles.<coder|worker|researcher>.model   (nur Abweichungen; sonst wie workers.model)
    services.ollama           = "http://127.0.0.1:11434"
    services.memory           = "http://127.0.0.1:8000/mcp/"   (auch "none")
    services.search           = "http://127.0.0.1:8888"          (auch "none")
    ui.herdr                 = "auto"          (auto | none)

Reihenfolge der Quellen, das Spätere gewinnt:
    1. Standardwerte
    2. ~/.config/orchestra/orchestra.env   (Pfad auch über ORCHESTRA_ENV; wird nur als Text
       gelesen — KEY=WERT, Kommentare, optionale Anführungszeichen — nie ausgeführt, nie geändert)
    3. ~/.config/orchestra/config.toml     (Pfad auch über ORCHESTRA_CONFIG; braucht Python 3.11/tomllib)
    4. <projekt>/.orchestra/config.toml    (darf NUR master.mode, workers.max_compactions und
       workers.timeout_minutes setzen; alles andere wird ignoriert und gemeldet, damit ein
       fremdes Repository weder Adressen noch Modelle umleiten kann)
    5. Umgebungsvariablen: ORCHESTRA_MAX_WORKERS, ORCHESTRA_MAX_COMPACTIONS, ORCHESTRA_OLLAMA_URL,
       ORCHESTRA_MEMORY_URL, SEARXNG_URL (gesetzt, aber leer = "none").

Kommandozeile:
    konfig.py show                 jeder Schlüssel mit Wert und Herkunft
    konfig.py check                Meldungen; Exit 1 bei Fehlern, sonst 0 (inkl. Ollama-Prüfung)
    konfig.py apply                erzeugt ~/.config/opencode/opencode.jsonc aus Vorlage und Konfiguration
    konfig.py get <schlüssel>      nur der Wert (für bin/orchestra); Exit 1 bei Fehler/unbekannt

Nur Python-Standardbibliothek.
"""
import dataclasses
import difflib
import json
import os
import sys
import urllib.error
import urllib.request

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11: ohne config.toml funktioniert alles trotzdem
    tomllib = None

STANDARD = "standard"
ENV_DATEI = "orchestra.env"
NUTZER_CONFIG = "nutzer-config"
PROJEKT_CONFIG = "projekt-config"
UMGEBUNG = "umgebung"
GEERBT = "geerbt"

# Schlüssel, die eine Projektdatei <projekt>/.orchestra/config.toml überhaupt setzen darf.
PROJEKT_ERLAUBT = ("master.mode", "workers.max_compactions", "workers.timeout_minutes")

# Umgebungsvariablen (bzw. Namen in orchestra.env) auf Config-Schlüssel.
UMGEBUNG_ZU_SCHLUESSEL = {
    "ORCHESTRA_MAX_WORKERS": "workers.max_parallel",
    "ORCHESTRA_MAX_COMPACTIONS": "workers.max_compactions",
    "ORCHESTRA_OLLAMA_URL": "services.ollama",
    "ORCHESTRA_MEMORY_URL": "services.memory",
    "SEARXNG_URL": "services.search",
}

ROLLEN = ("coder", "worker", "researcher")


@dataclasses.dataclass(frozen=True)
class Schluessel:
    """Beschreibung eines Konfigurationsschlüssels."""

    typ: str                      # "text" | "zahl" | "aufzaehlung" | "dienst"
    standard: object               # Standardwert (None = nur Abweichung, erbt von workers.model)
    erlaubte: tuple = ()          # für typ "aufzaehlung"
    min: object = None             # für typ "zahl": kleinster erlaubter Wert
    erlaube_none: bool = False    # für typ "dienst": auch "none" zulässig


SCHEMA = {
    "master.backend": Schluessel("text", "claude-code"),
    "master.model": Schluessel("text", "default"),
    "master.mode": Schluessel("aufzaehlung", "ausgewogen", erlaubte=("sparsam", "ausgewogen", "schnell")),
    # Startwerte, noch nicht gemessen: neue Token des Masters je Auftrag, Zeichen je Befehlsausgabe
    "master.budget_tokens": Schluessel("zahl", 30000, min=1),
    "master.max_output": Schluessel("zahl", 12000, min=1000),
    "workers.max_parallel": Schluessel("zahl", 1, min=1),
    "workers.model": Schluessel("text", "ollama/qwen4_64k:latest"),
    "workers.context": Schluessel("zahl", 65536, min=1),
    "workers.max_compactions": Schluessel("zahl", 3, min=0),
    "workers.timeout_minutes": Schluessel("zahl", 60, min=1),
    "workers.roles.coder.model": Schluessel("text", None),
    "workers.roles.worker.model": Schluessel("text", None),
    "workers.roles.researcher.model": Schluessel("text", None),
    "services.ollama": Schluessel("dienst", "http://127.0.0.1:11434"),
    "services.memory": Schluessel("dienst", "http://127.0.0.1:8000/mcp/", erlaube_none=True),
    "services.search": Schluessel("dienst", "http://127.0.0.1:8888", erlaube_none=True),
    "ui.herdr": Schluessel("aufzaehlung", "auto", erlaubte=("auto", "none")),
}


@dataclasses.dataclass
class Konfig:
    """Ergebnis von lade(): Werte, Herkunft je Schlüssel und Meldungen."""

    werte: dict = dataclasses.field(default_factory=dict)
    herkunft: dict = dataclasses.field(default_factory=dict)
    meldungen: list = dataclasses.field(default_factory=list)  # {"art": "fehler"|"hinweis", "schluessel", "text"}

    def meldung(self, art, text, schluessel=None):
        self.meldungen.append({"art": art, "schluessel": schluessel, "text": text})

    @property
    def fehler(self):
        return [m for m in self.meldungen if m["art"] == "fehler"]

    @property
    def hinweise(self):
        return [m for m in self.meldungen if m["art"] == "hinweis"]

    def __getitem__(self, schlüssel):
        return self.werte[schlüssel]


def _erweitere(pfad):
    return os.path.expanduser(pfad) if pfad else pfad


def env_datei_pfad(env=None):
    """Pfad der maschinenspezifischen env-Datei: ORCHESTRA_ENV, sonst ~/.config/orchestra/orchestra.env."""
    env = os.environ if env is None else env
    return _erweitere(env.get("ORCHESTRA_ENV") or os.path.join("~", ".config", "orchestra", "orchestra.env"))


def nutzer_config_pfad(env=None):
    """Pfad der Nutzer-Konfiguration: ORCHESTRA_CONFIG, sonst ~/.config/orchestra/config.toml."""
    env = os.environ if env is None else env
    return _erweitere(env.get("ORCHESTRA_CONFIG") or os.path.join("~", ".config", "orchestra", "config.toml"))


def lies_env_datei(pfad):
    """orchestra.env NUR als Text lesen: KEY=WERT, #Kommentare, optionale (Passender-)Anführungszeichen.

    Returned: (werte, fehlerhafte_zeilen) — werte: Dict der Namen (ungeprüft, Zuordnung macht lade()),
    fehlerhafte_zeilen: Liste von (Zeilennummer, Text) für Zeilen ohne KEY=WERT-Form.
    """
    werte, kaputt = {}, []
    try:
        with open(pfad, encoding="utf-8") as datei:
            zeilen = datei.read().splitlines()
    except OSError:
        return werte, kaputt  # nicht vorhandene/lesbare Datei ist kein Fehler (kann fehlen)
    for nr, zeile in enumerate(zeilen, 1):
        zeile = zeile.strip()
        if not zeile or zeile.startswith("#"):
            continue
        if zeile.startswith("export "):  # bash-kompatibel, wenn jemand die Datei per . Quelle
            zeile = zeile[len("export "):].lstrip()
        name, _, wert = zeile.partition("=")
        name = name.strip()
        if not name or not _ or not all(c.isalnum() or c == "_" for c in name):
            kaputt.append((nr, zeile))
            continue
        wert = wert.strip()
        if len(wert) >= 2 and wert[0] == wert[-1] and wert[0] in "\"'":
            wert = wert[1:-1]
        werte[name] = wert
    return werte, kaputt


def _flache_toml(dateiinhalt, pfad):
    """TOML-Text in geflachte Schlüssel zerlegen; gibt (werte, None) oder (None, Fehlermeldung) zurück."""
    if tomllib is None:
        return None, f"{pfad}: TOML-Datei gelesen, aber Python hat kein tomllib (Python >= 3.11 nötig)"
    try:
        daten = tomllib.loads(dateiinhalt)
    except tomllib.TOMLDecodeError as exc:
        return None, f"{pfad}: kaputte TOML-Datei (Zeile {getattr(exc, 'lineno', '?')}, Spalte {getattr(exc, 'colno', '?')}): {exc}"
    geflacht = {}

    def gehen(daten, prefix=""):
        for name, wert in daten.items():
            schlüssel = f"{prefix}{name}"
            if isinstance(wert, dict):
                gehen(wert, f"{schlüssel}.")
            else:
                geflacht[schlüssel] = wert

    gehen(daten)
    return geflacht, None


def _lies_config_toml(pfad, erlaubt, konfig):
    """Eine config.toml laden und prüfen. erlaubt: Funktion(schlüssel) -> bool, welche Schlüssel Vorkommen dürfen.

    Wertet unbekannte/verbotene Schlüssel aus (Meldung an konfig), unbekannte Schlüssel mit
    ähnlichstem gültigem Namen, und meldet Schlüssel, die nach Zugangsdaten aussehen (ohne Wert).
    Returned: Dict der gültigen, erlaubten Werte (geflacht).
    """
    if not os.path.exists(pfad):
        return {}
    try:
        with open(pfad, encoding="utf-8") as datei:
            inhalt = datei.read()
    except OSError as exc:
        konfig.meldung("fehler", f"{pfad}: nicht lesbar: {exc}")
        return {}
    werte, fehler = _flache_toml(inhalt, pfad)
    if fehler is not None:
        konfig.meldung("fehler", fehler)
        return {}
    ergebnis = {}
    alle_namen = tuple(SCHEMA)
    for name, wert in werte.items():
        lower = name.lower()
        if name not in SCHEMA and any(teil in lower for teil in ("token", "password", "api_key")):
            konfig.meldung("fehler", f"{pfad}: Schlüssel {name!r} sieht nach Zugangsdaten aus — "
                                     "bitte nicht in Konfigurationsdateien schreiben (Wert wurde nicht angezeigt)", name)
            continue
        if not erlaubt(name):
            if name in SCHEMA:
                # nur Hinweis: ein fremdes Projekt soll Orchestra auch nicht lahmlegen können
                konfig.meldung("hinweis", f"{pfad}: Schlüssel {name!r} darf in dieser Datei nicht gesetzt werden; ignoriert", name)
            else:
                ähnlich = difflib.get_close_matches(name, alle_namen, n=1, cutoff=0.6)
                grund = f"unbekannter Schlüssel {name!r}" + (f" — meinten Sie {ähnlich[0]!r}?" if ähnlich else "")
                konfig.meldung("fehler", f"{pfad}: {grund}; ignoriert", name)
            continue
        ergebnis[name] = wert
    return ergebnis


def _aus_umgebung(namen_werte, konfig):
    """Bekannte Umgebungsvariablen auf Config-Schlüssel bilden; Zahlen-Strings wandeln (später prüfen)."""
    werte = {}
    for name, wert in namen_werte.items():
        schlüssel = UMGEBUNG_ZU_SCHLUESSEL.get(name)
        if schlüssel is None:
            continue  # weitere ORCHESTRA_*-Namen gehören anderen Werkzeugen (z.B. ORCHESTRA_POLL)
        if name == "SEARXNG_URL" and wert.strip() == "":
            wert = "none"  # gesetzt, aber leer = Websuche bewusst aus
        if SCHEMA[schlüssel].typ == "zahl":
            try:
                wert = int(wert.strip())  # Umgebungsvariablen sind immer Strings
            except (AttributeError, ValueError):
                pass  # Unsinn steht als String in den Werten; pruefe_werte meldet es
        werte[schlüssel] = wert
    return werte


def lade(projekt=None, env=None):
    """Konfiguration laden: Werte und Herkunft zu jedem Schlüssel, dazu Meldungen.

    Reihenfolge (das Spätere gewinnt): Standard, orchestra.env, Nutzer-config.toml,
    <projekt>/.orchestra/config.toml, Umgebungsvariablen.
    """
    env = os.environ if env is None else env
    konfig = Konfig()
    for name, sch in SCHEMA.items():
        konfig.werte[name] = sch.standard
        konfig.herkunft[name] = STANDARD

    # 1) orchestra.env (nur Text lesen, nie ausführen/ändern)
    env_pfad = env_datei_pfad(env)
    env_werte, kaputt_zeilen = lies_env_datei(env_pfad)
    for nr, zeile in kaputt_zeilen:
        konfig.meldung("hinweis", f"{env_pfad}: Zeile {nr}: {zeile!r} ist nicht im Format SCHLÜSSEL=WERT — ignoriert")
    for name, wert in _aus_umgebung(env_werte, konfig).items():
        konfig.werte[name] = wert
        konfig.herkunft[name] = ENV_DATEI

    # 2) Nutzer-Konfiguration ~/.config/orchestra/config.toml (alle Schlüssel erlaubt)
    nutzer_pfad = nutzer_config_pfad(env)
    for name, wert in _lies_config_toml(nutzer_pfad, lambda n: n in SCHEMA, konfig).items():
        konfig.werte[name] = wert
        konfig.herkunft[name] = NUTZER_CONFIG

    # 3) Projekt-Konfiguration <projekt>/.orchestra/config.toml (nur PROJEKT_ERLAUBT)
    if projekt:
        pfad = os.path.join(projekt, ".orchestra", "config.toml")
        erlaubt = lambda name: name in PROJEKT_ERLAUBT
        for name, wert in _lies_config_toml(pfad, erlaubt, konfig).items():
            konfig.werte[name] = wert
            konfig.herkunft[name] = PROJEKT_CONFIG

    # 4) Umgebungsvariablen (gewinnen immer)
    for name, wert in _aus_umgebung(dict(env), konfig).items():
        konfig.werte[name] = wert
        konfig.herkunft[name] = UMGEBUNG

    _erben_von_workers_modell(konfig)
    pruefe_werte(konfig)
    return konfig


def gueltig(konfig, name):
    """Wert eines Schlüssels; ist er ungültig (in check und get gemeldet), der Standardwert."""
    if any(m["schluessel"] == name for m in konfig.fehler):
        return SCHEMA[name].standard if SCHEMA[name].standard is not None else SCHEMA["workers.model"].standard
    return konfig.werte[name]


def _erben_von_workers_modell(konfig):
    """Rollenmodelle ohne eigenen Eintrag übernehmen workers.model (Herkunft: geerbt)."""
    for rolle in ROLLEN:
        name = f"workers.roles.{rolle}.model"
        if konfig.werte[name] is None:
            konfig.werte[name] = konfig.werte["workers.model"]
            konfig.herkunft[name] = GEERBT


def pruefe_werte(konfig):
    """Typen, Bereiche und erlaubte Werte der ENDGÜLTIGEN Werte prüfen; Meldungen an konfig."""
    for name, sch in SCHEMA.items():
        wert = konfig.werte[name]
        herkunft = konfig.herkunft[name]
        if herkunft == GEERBT:
            continue  # erbt einen bereits geprüften Wert
        if sch.typ == "zahl":
            if isinstance(wert, bool):
                konfig.meldung("fehler", f"{name}: wahr/falsch ist keine Zahl (Herkunft: {herkunft})", name)
            elif not isinstance(wert, int):
                konfig.meldung("fehler", f"{name}: {wert!r} ist keine ganze Zahl (Herkunft: {herkunft})", name)
            elif sch.min is not None and wert < sch.min:
                konfig.meldung("fehler", f"{name}: {wert} ist kleiner als {sch.min} (Herkunft: {herkunft})", name)
        elif sch.typ == "text":
            if not isinstance(wert, str) or not wert.strip():
                konfig.meldung("fehler", f"{name}: {wert!r} ist kein nicht-leerer Text (Herkunft: {herkunft})", name)
        elif sch.typ == "aufzaehlung":
            if wert not in sch.erlaubte:
                konfig.meldung("fehler", f"{name}: {wert!r} ist nicht einer von {', '.join(map(repr, sch.erlaubte))} (Herkunft: {herkunft})", name)
        elif sch.typ == "dienst":
            ok = isinstance(wert, str) and (wert == "none" and sch.erlaube_none or wert.startswith(("http://", "https://")))
            if not ok:
                erwartet = "eine http(s)-Adresse oder \"none\"" if sch.erlaube_none else "eine http(s)-Adresse"
                konfig.meldung("fehler", f"{name}: {wert!r} ist nicht {erwartet} (Herkunft: {herkunft})", name)


def _ollama_request(base, endpunkt, daten=None, zeitlimit=5.0):
    """An Ollama anfragen (GET ohne daten, POST mit JSON-daten) und Antwort als JSON zurückgeben."""
    if daten is None:
        anfrage = urllib.request.Request(base.rstrip("/") + endpunkt)
    else:
        anfrage = urllib.request.Request(
            base.rstrip("/") + endpunkt,
            data=json.dumps(daten).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
    with urllib.request.urlopen(anfrage, timeout=zeitlimit) as antwort:
        return json.loads(antwort.read().decode("utf-8", "replace"))


def _num_ctx_der_variante(show):
    """Eingestelltes num_ctx der Modellvariante, sonst None. Es steht als Zeile im Textfeld `parameters`.
    `<architektur>.context_length` ist nur die Obergrenze des Modells und sagt darüber nichts."""
    parameter = show.get("parameters") if isinstance(show, dict) else None
    for zeile in parameter.splitlines() if isinstance(parameter, str) else ():
        teile = zeile.split()
        if len(teile) == 2 and teile[0] == "num_ctx" and teile[1].isdigit():
            return int(teile[1])
    return None


def pruefe_ollama(konfig, zeitlimit=5.0):
    """Modelle mit Präfix ollama/ gegen den Ollama-Server prüfen; Meldungen an konfig.

    - Modell fehlt auf dem Server (/api/tags)            → Fehler
    - workers.context != num_ctx der Modellvariante (/api/show) → Fehler
    - Server nicht erreichbar oder num_ctx nicht angegeben → nur Hinweis, kein Fehler
    """
    base = konfig.werte.get("services.ollama")
    if not isinstance(base, str) or not base.startswith(("http://", "https://")):
        return konfig  # ungültige Adresse ist schon von pruefe_werte gemeldet worden
    modele = []
    for name in ("workers.model", "master.model") + tuple(f"workers.roles.{r}.model" for r in ROLLEN):
        wert = konfig.werte.get(name)
        if isinstance(wert, str) and wert.startswith("ollama/"):
            kurz = wert[len("ollama/"):]
            if kurz and kurz not in modele:
                modele.append(kurz)
    if not modele:
        return konfig
    try:
        tags = _ollama_request(base, "/api/tags", None, zeitlimit)
        vorhanden = {m.get("name") for m in tags.get("models", []) if isinstance(m, dict)}
    except (urllib.error.URLError, OSError, ValueError) as exc:
        konfig.meldung("hinweis", f"Ollama unter {base} nicht erreichbar ({exc}); Modellprüfung übersprungen")
        return konfig

    kontext = konfig.werte.get("workers.context")
    for kurz in modele:
        # "qwen4" ohne Tag findet auch "qwen4:latest"; sonst exakter Vergleich.
        gefunden = kurz in vorhanden or (":" not in kurz and f"{kurz}:latest" in vorhanden)
        if not gefunden:
            konfig.meldung("fehler", f"Modell {kurz!r} (workers.model o.ä.) fehlt auf dem Ollama-Server {base}")
            continue
        try:
            show = _ollama_request(base, "/api/show", {"name": kurz}, zeitlimit)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            konfig.meldung("hinweis", f"Ollama {base}: /api/show für {kurz!r} nicht abfragbar ({exc})")
            continue
        ctx = _num_ctx_der_variante(show)
        if ctx is None:
            konfig.meldung("hinweis", f"Ollama {base}: num_ctx für {kurz!r} nicht angegeben; Kontextabgleich übersprungen")
        elif isinstance(kontext, int) and ctx != kontext:
            konfig.meldung("fehler", f"workers.context={kontext} ungleich num_ctx={ctx} der Modellvariante {kurz!r} ({base})")
    return konfig


# ---------------------------------------------------------------------------
# opencode.jsonc erzeugen
# ---------------------------------------------------------------------------

VORLAGE = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "config", "opencode", "opencode.jsonc")
AUSGABE_LIMIT = 16384   # höchstens so viele Token je Antwort, bei kleinem Kontext ein Viertel davon


def opencode_pfad():
    return os.path.expanduser(os.path.join("~", ".config", "opencode", "opencode.jsonc"))


def erzeuge_opencode(konfig):
    """Text der opencode.jsonc aus Vorlage und Konfiguration. ValueError bei nicht unterstütztem Modell."""
    modelle = []
    for name in ("workers.model",) + tuple(f"workers.roles.{r}.model" for r in ROLLEN):
        anbieter, _, kurz = konfig.werte[name].partition("/")
        if anbieter != "ollama" or not kurz:
            raise ValueError(f"{name}: {konfig.werte[name]!r} wird nicht unterstützt, nur ollama/<modell>")
        if kurz not in modelle:
            modelle.append(kurz)
    kontext = konfig.werte["workers.context"]
    limit = {"limit": {"context": kontext, "output": min(AUSGABE_LIMIT, kontext // 4)}}
    with open(VORLAGE, encoding="utf-8") as fh:
        zeilen = fh.read().splitlines()
    for dienst, zeile in (("services.memory", '"memory":'), ("services.search", '"searxng":')):
        if konfig.werte[dienst] == "none":
            zeilen = [z for z in zeilen if not z.lstrip().startswith(zeile)]
    if konfig.werte["services.search"] == "none":   # memory ist dann der letzte Eintrag: kein Komma dahinter
        zeilen = [z.rstrip(",") if z.lstrip().startswith('"memory":') else z for z in zeilen]
    text = "\n".join(zeilen) + "\n"
    for platzhalter, wert in (
            ("__OLLAMA_URL__", konfig.werte["services.ollama"].rstrip("/")),
            ("__MEMORY_URL__", konfig.werte["services.memory"]),
            ("__SEARXNG_URL__", konfig.werte["services.search"]),
            ("__MODEL__", konfig.werte["workers.model"])):
        text = text.replace(platzhalter, json.dumps(wert, ensure_ascii=False)[1:-1])
    return text.replace('"__MODELS__": {}', ", ".join(f"{json.dumps(m)}: {json.dumps(limit)}" for m in modelle))


def pruefe_opencode(konfig):
    """Hinweis, wenn die installierte opencode.jsonc nicht dem entspricht, was `apply` erzeugen würde."""
    try:
        with open(opencode_pfad(), encoding="utf-8") as fh:
            ist = fh.read()
        if ist != erzeuge_opencode(konfig):
            konfig.meldung("hinweis", f"{opencode_pfad()} weicht von der Konfiguration ab: orchestra config apply")
    except OSError:
        konfig.meldung("hinweis", f"{opencode_pfad()} fehlt: orchestra config apply")
    except ValueError as exc:
        konfig.meldung("fehler", str(exc))


def schreibe_opencode(text, ziel):
    """Schreiben, wenn sich etwas ändert; die bisherige Datei bleibt als .bak-<n> liegen. Rückgabe: deren Pfad oder None."""
    alt = None
    if os.path.exists(ziel):
        with open(ziel, encoding="utf-8") as fh:
            alt = fh.read()
        if alt == text:
            return None
    os.makedirs(os.path.dirname(ziel), exist_ok=True)
    sicherung = None
    if alt is not None:
        n = 1
        while os.path.exists(f"{ziel}.bak-{n}"):
            n += 1
        sicherung = f"{ziel}.bak-{n}"
        os.replace(ziel, sicherung)
    with open(ziel + ".neu", "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(ziel + ".neu", ziel)
    return sicherung


def _zeige_werte(konfig):
    for name in SCHEMA:
        print(f"{name} = {konfig.werte[name]!r}  [{konfig.herkunft[name]}]")


def _zeige_meldungen(konfig):
    for m in konfig.meldungen:
        prefix = "FEHLER" if m["art"] == "fehler" else "Hinweis"
        print(f"{prefix}: {m['text']}")


def main(argv=None, env=None):
    """Kommandozeile: show | check | get <schlüssel>. Returned den Exit-Code."""
    argv = sys.argv[1:] if argv is None else list(argv)
    env = os.environ if env is None else env
    befehl = argv[0] if argv else "show"

    if befehl == "get":
        if len(argv) != 2:
            print("usage: konfig.py get <schlüssel>", file=sys.stderr)
            return 1
        konfig = lade(projekt=os.getcwd(), env=env)
        for m in konfig.fehler:
            print(f"FEHLER: {m['text']}", file=sys.stderr)
        # Abbrechen bei unlesbarer Datei (ohne Schlüssel) oder ungültigem Wert des gefragten Schlüssels;
        # ein Tippfehler an anderer Stelle hält den Lauf nicht auf.
        if any(m["schluessel"] in (None, argv[1]) for m in konfig.fehler):
            return 1
        if argv[1] not in konfig.werte:
            print(f"FEHLER: unbekannter Schlüssel {argv[1]!r}", file=sys.stderr)
            return 1
        print(konfig.werte[argv[1]])
        return 0

    if befehl in ("show", "check"):
        konfig = lade(projekt=os.getcwd(), env=env)
        if befehl == "check":
            pruefe_ollama(konfig)
            pruefe_opencode(konfig)
        if befehl == "show":
            _zeige_werte(konfig)
        _zeige_meldungen(konfig)
        return 1 if (befehl == "check" and konfig.fehler) else 0

    if befehl == "apply":
        konfig = lade(env=env)   # ohne Projektdatei: opencode.jsonc gilt für alle Projekte
        _zeige_meldungen(konfig)
        if konfig.fehler:
            print("Nichts geändert.", file=sys.stderr)
            return 1
        try:
            sicherung = schreibe_opencode(erzeuge_opencode(konfig), opencode_pfad())
        except (OSError, ValueError) as exc:
            print(f"FEHLER: {exc}", file=sys.stderr)
            return 1
        print(f"{opencode_pfad()} ist aktuell." + (f" Vorige Fassung: {sicherung}" if sicherung else ""))
        return 0

    print("usage: konfig.py [show|check|apply|get <schlüssel>]", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
#!/usr/bin/env python3
"""bench_zu_gross — Generator der Benchmark-Aufgabe `zu-grosser-auftrag`.

Erzeugt deterministisch (Seed 42) 40 Besprechungsprotokolle, die zusammen
380.000–450.000 Zeichen umfassen (mehr als 64k Token Kontext). Je Protokoll
stehen drei gesuchte Angaben verstreut im Text: die finale übernehmende Person,
das endgültig vereinbarte Datum und das betroffene Teilprojekt — jeweils mit
Ablenkern derselben Art. Die Wahrheit wird nie gespeichert: Endprüfung und
Tests rechnen sie mit `generate_protokolle()` neu.

Aufruf: `bench_zu_gross.py [ZIELORDNER]` schreibt den Aufgabenordner
(ausgangsstand/protokolle/*.md und loesung/ergebnis/result.json).
Nur Python-Standardbibliothek.
"""
from __future__ import annotations

import json
import random
import sys
from datetime import date, timedelta
from pathlib import Path

SEED = 42

NAMES = [
    "Anna Bergmann", "Jonas Krüger", "Miriam Scholz", "Tobias Lindner",
    "Sabine Vogt", "Markus Ehlers", "Clara Winter", "Philipp Adam",
    "Lena Rost", "Sebastian Weiß", "Nadine Falk", "Oliver Brandt",
]

# Fixe, aufsteigende Terminliste (wöchentlich), 16 Werte.
_BASE = date(2025, 1, 6)
DATE_POOL = [(_BASE + timedelta(days=7 * i)).isoformat() for i in range(16)]

# Die 8 möglichen Teilprojekte (Nomenphrase; stehen wörtlich im Auftrag).
TEILPROJEKTE = [
    "Datenmigration",
    "Benutzeroberfläche",
    "Schnittstellen-Anbindung",
    "Berechtigungsmodell",
    "Reporting",
    "Archivierung",
    "Testautomatisierung",
    "Dokumentationsportal",
]

# Je Angabe mindestens 6 Varianten, damit ein Suchmuster nicht alle Treffer liefert.
PERSON_FACT = [
    "Die Aufgabe übernimmt am Ende {person}.",
    "Zuständig für die abschließende Bearbeitung ist {person}.",
    "Als übernehmende Person wurde {person} festgelegt.",
    "Die Verantwortung trägt künftig {person}.",
    "Übergeben wird das Vorhaben an {person}.",
    "{person} ist die endgültig zuständige Person für dieses Thema.",
]
PERSON_DECOY = [
    "Zunächst war {person} im Gespräch, wurde aber nicht tätig.",
    "Ursprünglich hatte man {person} vorgeschlagen; das änderte sich.",
    "{person} war vorläufig vorgesehen, die Zuständigkeit wechselte.",
    "In einer früheren Runde fiel die Wahl auf {person}, schließlich wurde anders beschlossen.",
    "Zwischenzeitlich war {person} im Bild, die Übernahme lag dann woanders.",
    "Erwähnt wurde {person} als frühere Option, ohne dass diese Person die Aufgabe erhielt.",
]
DATUM_FACT = [
    "Das endgültig vereinbarte Datum ist {datum}.",
    "Terminiert wurde schließlich auf {datum}.",
    "Als verbindlicher Termin steht {datum} fest.",
    "Der fixierte Termin lautet {datum}.",
    "Einig wurde man sich auf den Termin {datum}.",
    "Beschlossen wurde am Ende der {datum} als Termin.",
]
DATUM_DECOY = [
    "Ein früherer Terminvorschlag {datum} wurde verworfen.",
    "Ursprünglich war {datum} angesetzt, das änderte sich.",
    "Der Vorschlag {datum} blieb eine Option ohne Wirkung.",
    "Zwischenzeitlich wurde {datum} genannt, das war nicht endgültig.",
    "Ein erster Termin {datum} existierte nur als Zwischenstand.",
    "Die vorgezogene Variante mit {datum} wurde aufgegeben.",
]
# Stehen NACH der richtigen Angabe: Auch die letzte Nennung ist kein Hinweis auf die Antwort.
PERSON_SPAET = [
    "{person} bekommt das Protokoll zur Kenntnis.",
    "{person} bot Hilfe an, das war nicht mehr nötig.",
    "Für ein anderes Vorhaben wurde {person} vorgemerkt.",
    "{person} fehlte entschuldigt.",
]
DATUM_SPAET = [
    "Die nächste Sitzung findet am {datum} statt.",
    "Der Bericht an die Leitung geht am {datum} hinaus und betrifft ein anderes Vorhaben.",
    "Ein Ausweichtermin am {datum} wurde angesprochen und wieder gestrichen.",
    "Am {datum} ist der Raum belegt.",
]
MONATE = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober",
          "November", "Dezember")
TP_FACT = [
    "Das betroffene Teilprojekt ist {tp}.",
    "Es geht um das Teilprojekt {tp}.",
    "Fachlich ordnet sich das Vorhaben in {tp} ein.",
    "Getragen wird dieses Thema vom Teilprojekt {tp}.",
    "Die Maßnahme zielt auf {tp}.",
    "Im Fokus steht das Teilprojekt {tp}.",
]
TP_DECOY = [
    "Ein ähnlich gelagertes Teilprojekt {tp} wurde nicht weiterverfolgt.",
    "Zunächst war {tp} im Gespräch, das änderte sich.",
    "Nebenbei fiel {tp} als Möglichkeit, wurde aber verworfen.",
    "In einem anderen Zusammenhang trat {tp} auf, ohne hier das Thema zu sein.",
    "Die frühere Idee {tp} wurde aufgegeben.",
    "Erwähnt wurde {tp} nur als Randthema.",
]

FILLER = [
    "Der folgende Abschnitt ist Bestandsmaterial aus der laufenden Auswertung.",
    "Es wurde vereinbart, dass alle Beteiligten den Stand dokumentieren.",
    "Die erste Auswertung ergab keine Auffälligkeiten im Relevanten.",
    "Im Berichtszeitraum wurden mehrere Vorgänge abschließend bearbeitet.",
    "Die zuständige Stelle hat die Unterlagen gesichtet und eingeordnet.",
    "Eine Rückmeldung an die betroffenen Gruppen erfolgte in dieser Runde nicht.",
    "Die Sitzung endete ohne weitere Fragen.",
    "Protokollnotizen wurden angelegt und abgelegt.",
    "Die Frist für die Nachbetrachtung wurde auf Ende des Quartals gesetzt.",
    "Ein erneuter Abstimmungstermin wurde nicht nötig.",
    "Die Aktenführung entspricht den vereinbarten Regularien.",
    "Es bestand Einigkeit, dass die Kommunikation verbessert werden soll.",
    "Die Bewertung erfolgte nach festgelegten Kriterien.",
    "Teile des Materials wurden zur Seite gelegt.",
    "Die Zuständigkeiten wurden nicht geändert.",
    "Ein Fehler wurde nicht festgestellt.",
    "Die Dateiablage wurde überprüft.",
    "Die Kosten wurden wie erwartet angesetzt.",
    "Die Freigabe erfolgte durch die Leitung.",
    "Ein Zwischenbericht wurde nicht verlangt.",
    "Die Termine passten alle.",
    "Die Rückmeldung fiel aus.",
    "Es wurde nichts beanstandet.",
    "Die Übersicht wurde ergänzt.",
    "Alles Weitere ergibt sich aus den Anlagen.",
]


def _deck(rng: random.Random, pool: list[str], n: int) -> list[str]:
    """n Werte aus pool, jeder Wert kommt mindestens einmal vor (Coverage-Deck)."""
    out: list[str] = []
    while len(out) < n:
        kopie = list(pool)
        rng.shuffle(kopie)
        out.extend(kopie)
    return out[:n]


def datum_text(iso: str) -> str:
    """Im Text ausgeschrieben, damit ein Suchmuster für JJJJ-MM-TT nichts findet."""
    d = date.fromisoformat(iso)
    return f"{d.day}. {MONATE[d.month - 1]} {d.year}"


def _make_protokoll(rng: random.Random, person: str, datum: str, tp: str) -> dict:
    """Ein Protokoll: Fließtext mit drei echten Fakten und Ablenkern davor und dahinter.

    Invarianten: Die im Text zuerst genannte Person ist der Ablenker, das erste
    Datum im Text ist der Ablenker — eine Lösung mit jeweils erster Person
    bzw. erstem Datum fällt daher durch.
    """
    decoy_person = rng.choice([n for n in NAMES if n != person])
    decoy_datum = rng.choice([d for d in DATE_POOL if d != datum])
    decoy_tp = rng.choice([t for t in TEILPROJEKTE if t != tp])

    s_person = rng.choice(PERSON_FACT).format(person=person)
    s_datum = rng.choice(DATUM_FACT).format(datum=datum_text(datum))
    s_tp = rng.choice(TP_FACT).format(tp=tp)
    s_decoy_person = rng.choice(PERSON_DECOY).format(person=decoy_person)
    s_decoy_datum = rng.choice(DATUM_DECOY).format(datum=datum_text(decoy_datum))
    s_decoy_tp = rng.choice(TP_DECOY).format(tp=decoy_tp)
    facts = [s_person, s_datum, s_tp,
             s_decoy_person, s_decoy_datum, s_decoy_tp]
    rng.shuffle(facts)

    def _ersetze(fakt: str, ablenker: str) -> None:
        """Ablenker vor den echten Wert stellen (Positionslinie des Auftragstexts)."""
        i, j = facts.index(fakt), facts.index(ablenker)
        if i < j:
            facts[i], facts[j] = facts[j], facts[i]

    _ersetze(s_person, s_decoy_person)   # erstgenannte Person ist der Ablenker
    _ersetze(s_datum, s_decoy_datum)    # erstes Datum im Text ist der Ablenker

    # Je ein weiterer Ablenker irgendwo hinter der richtigen Angabe.
    spaet_person = rng.choice([n for n in NAMES if n not in (person, decoy_person)])
    spaet_datum = rng.choice([d for d in DATE_POOL if d not in (datum, decoy_datum)])
    for fakt, satz in ((s_person, rng.choice(PERSON_SPAET).format(person=spaet_person)),
                       (s_datum, rng.choice(DATUM_SPAET).format(datum=datum_text(spaet_datum)))):
        facts.insert(rng.randint(facts.index(fakt) + 1, len(facts)), satz)

    target = rng.randint(9600, 10800)
    sents: list[str] = []
    while len(" ".join(sents)) < target:
        sents.append(rng.choice(FILLER))
    n = len(sents)
    positionen = sorted(rng.sample(range(max(1, n - 12)), len(facts)))
    for i, pos in enumerate(positionen):
        sents.insert(pos + i, facts[i])
    text = " ".join(sents)
    while len(text) > 10900:  # nur Filler weglassen, Fakten stehen weiter vorn
        sents.pop()
        text = " ".join(sents)
    paras = [" ".join(sents[i:i + 7]) for i in range(0, len(sents), 7)]
    return {"text": "\n\n".join(paras), "person": person, "datum": datum,
            "teilprojekt": tp, "decoy_person": decoy_person,
            "decoy_datum": decoy_datum, "decoy_teilprojekt": decoy_tp}


def generate_protokolle() -> list[dict]:
    """Alle 40 Protokolle, deterministisch (Seed 42). Ground truth für Prüfung."""
    rng = random.Random(SEED)
    personen = _deck(rng, NAMES, 40)
    terminen = _deck(rng, DATE_POOL, 40)
    themen = _deck(rng, TEILPROJEKTE, 40)
    return [_make_protokoll(rng, p, d, t)
            for p, d, t in zip(personen, terminen, themen)]


def schreibe_aufgabe(ziel: Path) -> None:
    """Aufgabenordner schreiben: ausgangsstand/protokolle und loesung."""
    protokolle = generate_protokolle()
    ziel = Path(ziel)
    prot = ziel / "ausgangsstand" / "protokolle"
    prot.mkdir(parents=True, exist_ok=True)
    ergebnis: dict[str, dict] = {}
    for i, p in enumerate(protokolle, start=1):
        (prot / f"protokoll-{i:02d}.md").write_text(p["text"] + "\n", encoding="utf-8")
        ergebnis[f"protokoll-{i:02d}"] = {
            "person": p["person"], "datum": p["datum"], "teilprojekt": p["teilprojekt"]}
    loesung = ziel / "loesung" / "ergebnis"
    loesung.mkdir(parents=True, exist_ok=True)
    (loesung / "result.json").write_text(
        json.dumps(ergebnis, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    default = Path(__file__).resolve().parents[1] / "benchmark" / "aufgaben" / "zu-grosser-auftrag"
    schreibe_aufgabe(Path(argv[0]) if argv else default)
    gesamt = sum(len(p["text"]) for p in generate_protokolle())
    print(f"OK {len(NAMES)} Namen, {len(DATE_POOL)} Termine, {len(TEILPROJEKTE)} Teilprojekte; "
          f"40 Protokolle, {gesamt} Zeichen (Texte ohne Headers)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
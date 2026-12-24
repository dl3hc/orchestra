#!/usr/bin/env python3
"""bench_oversized — Generator der Benchmark-Aufgabe `oversized-brief`.

Erzeugt deterministisch (Seed 42) 40 Besprechungsprotokolle, die zusammen
380.000–450.000 Zeichen umfassen (mehr als 64k Token Kontext). Je Protokoll
stehen drei gesuchte Angaben verstreut im Text: die finale übernehmende Person,
das endgültig vereinbarte Datum und das betroffene Teilprojekt — jeweils mit
Ablenkern derselben Art. Die Wahrheit wird nie gespeichert: Endprüfung und
Tests rechnen sie mit `generate_protokolle()` neu.

Aufruf: `bench_oversized.py [ZIELORDNER]` schreibt den Aufgabenordner
(start_state/minutes/*.md und solution/result/result.json).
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
SUBPROJECTS = [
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
DATE_FACT = [
    "Das endgültig vereinbarte Datum ist {date_value}.",
    "Terminiert wurde schließlich auf {date_value}.",
    "Als verbindlicher Termin steht {date_value} fest.",
    "Der fixierte Termin lautet {date_value}.",
    "Einig wurde man sich auf den Termin {date_value}.",
    "Beschlossen wurde am Ende der {date_value} als Termin.",
]
DATE_DECOY = [
    "Ein früherer Terminvorschlag {date_value} wurde verworfen.",
    "Ursprünglich war {date_value} angesetzt, das änderte sich.",
    "Der Vorschlag {date_value} blieb eine Option ohne Wirkung.",
    "Zwischenzeitlich wurde {date_value} genannt, das war nicht endgültig.",
    "Ein erster Termin {date_value} existierte nur als Zwischenstand.",
    "Die vorgezogene Variante mit {date_value} wurde aufgegeben.",
]
# Stehen NACH der richtigen Angabe: Auch die letzte Nennung ist kein Hinweis auf die Antwort.
PERSON_LATE = [
    "{person} bekommt das Protokoll zur Kenntnis.",
    "{person} bot Hilfe an, das war nicht mehr nötig.",
    "Für ein anderes Vorhaben wurde {person} vorgemerkt.",
    "{person} fehlte entschuldigt.",
]
DATE_LATE = [
    "Die nächste Sitzung findet am {date_value} statt.",
    "Der Bericht an die Leitung geht am {date_value} hinaus und betrifft ein anderes Vorhaben.",
    "Ein Ausweichtermin am {date_value} wurde angesprochen und wieder gestrichen.",
    "Am {date_value} ist der Raum belegt.",
]
MONTHS = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober",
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
        copy_dir = list(pool)
        rng.shuffle(copy_dir)
        out.extend(copy_dir)
    return out[:n]


def date_text(iso: str) -> str:
    """Im Text ausgeschrieben, damit ein Suchmuster für JJJJ-MM-TT nichts findet."""
    d = date.fromisoformat(iso)
    return f"{d.day}. {MONTHS[d.month - 1]} {d.year}"


def _make_minutes(rng: random.Random, person: str, date_value: str, tp: str) -> dict:
    """Ein Protokoll: Fließtext mit drei echten Fakten und Ablenkern davor und dahinter.

    Invarianten: Die im Text zuerst genannte Person ist der Ablenker, das erste
    Datum im Text ist der Ablenker — eine Lösung mit jeweils erster Person
    bzw. erstem Datum fällt daher durch.
    """
    decoy_person = rng.choice([n for n in NAMES if n != person])
    decoy_date = rng.choice([d for d in DATE_POOL if d != date_value])
    decoy_tp = rng.choice([t for t in SUBPROJECTS if t != tp])

    s_person = rng.choice(PERSON_FACT).format(person=person)
    s_date = rng.choice(DATE_FACT).format(date_value=date_text(date_value))
    s_tp = rng.choice(TP_FACT).format(tp=tp)
    s_decoy_person = rng.choice(PERSON_DECOY).format(person=decoy_person)
    s_decoy_date = rng.choice(DATE_DECOY).format(date_value=date_text(decoy_date))
    s_decoy_tp = rng.choice(TP_DECOY).format(tp=decoy_tp)
    facts = [s_person, s_date, s_tp,
             s_decoy_person, s_decoy_date, s_decoy_tp]
    rng.shuffle(facts)

    def _replace(fact_entry: str, decoy: str) -> None:
        """Ablenker vor den echten Wert stellen (Positionslinie des Auftragstexts)."""
        i, j = facts.index(fact_entry), facts.index(decoy)
        if i < j:
            facts[i], facts[j] = facts[j], facts[i]

    _replace(s_person, s_decoy_person)   # erstgenannte Person ist der Ablenker
    _replace(s_date, s_decoy_date)    # erstes Datum im Text ist der Ablenker

    # Je ein weiterer Ablenker irgendwo hinter der richtigen Angabe.
    late_person = rng.choice([n for n in NAMES if n not in (person, decoy_person)])
    late_date = rng.choice([d for d in DATE_POOL if d not in (date_value, decoy_date)])
    for fact_entry, sentence in ((s_person, rng.choice(PERSON_LATE).format(person=late_person)),
                       (s_date, rng.choice(DATE_LATE).format(date_value=date_text(late_date)))):
        facts.insert(rng.randint(facts.index(fact_entry) + 1, len(facts)), sentence)

    target = rng.randint(9600, 10800)
    sents: list[str] = []
    while len(" ".join(sents)) < target:
        sents.append(rng.choice(FILLER))
    n = len(sents)
    position_list = sorted(rng.sample(range(max(1, n - 12)), len(facts)))
    for i, pos in enumerate(position_list):
        sents.insert(pos + i, facts[i])
    text = " ".join(sents)
    while len(text) > 10900:  # nur Filler weglassen, Fakten stehen weiter vorn
        sents.pop()
        text = " ".join(sents)
    paragraphs = [" ".join(sents[i:i + 7]) for i in range(0, len(sents), 7)]
    return {"text": "\n\n".join(paragraphs), "person": person, "date": date_value,
            "subproject": tp, "decoy_person": decoy_person,
            "decoy_date": decoy_date, "decoy_subproject": decoy_tp}


def generate_minutes() -> list[dict]:
    """Alle 40 Protokolle, deterministisch (Seed 42). Ground truth für Prüfung."""
    rng = random.Random(SEED)
    persons = _deck(rng, NAMES, 40)
    terminen = _deck(rng, DATE_POOL, 40)
    topics = _deck(rng, SUBPROJECTS, 40)
    return [_make_minutes(rng, p, d, t)
            for p, d, t in zip(persons, terminen, topics)]


def write_case(target: Path) -> None:
    """Aufgabenordner schreiben: start_state/protokolle und loesung."""
    minutes_list = generate_minutes()
    target = Path(target)
    minutes_dir = target / "start_state" / "minutes"
    minutes_dir.mkdir(parents=True, exist_ok=True)
    result: dict[str, dict] = {}
    for i, p in enumerate(minutes_list, start=1):
        (minutes_dir / f"minutes-{i:02d}.md").write_text(p["text"] + "\n", encoding="utf-8")
        result[f"minutes-{i:02d}"] = {
            "person": p["person"], "date": p["date"], "subproject": p["subproject"]}
    solution = target / "solution" / "result"
    solution.mkdir(parents=True, exist_ok=True)
    (solution / "result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    default = Path(__file__).resolve().parents[1] / "benchmark" / "cases" / "oversized-brief"
    write_case(Path(argv[0]) if argv else default)
    total = sum(len(p["text"]) for p in generate_minutes())
    print(f"OK {len(NAMES)} Namen, {len(DATE_POOL)} Termine, {len(SUBPROJECTS)} Teilprojekte; "
          f"40 Protokolle, {total} Zeichen (Texte ohne Headers)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
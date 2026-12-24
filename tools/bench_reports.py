"""The 30 generated reports of the benchmark task `berichte-auswerten` (seed 42).

The final check recomputes the truth with `generate_berichte()`, so it is never stored in the worker folder.
"""
from __future__ import annotations

import random

NAMES = [
    "Anna Bergmann", "Jonas Krüger", "Miriam Scholz", "Tobias Lindner",
    "Sabine Vogt", "Markus Ehlers", "Clara Winter", "Philipp Adam",
    "Lena Rost", "Sebastian Weiß", "Nadine Falk", "Oliver Brandt",
]

# Die 8 möglichen Maßnahmen (Nomenphrase; werden in c-context.md wörtlich genannt).
MEASURES = [
    "ein wöchentliches Review",
    "verpflichtende automatische Tests",
    "eine Dokumentationspflicht",
    "eine Prüfung der Zugriffsberechtigungen",
    "einen regelmäßigen Schulungstermin",
    "ein erweitertes Monitoring",
    "eine Vereinfachung des Prozesses",
    "eine überarbeitete Backup-Strategie",
]

# Je Fakt mindestens 5 verschiedene Formulierungen, damit ein grep nach der
# Formulierung nicht alle Treffer liefert.
PERSON_TEMPLATES = [
    "Verantwortlich für diesen Themenkomplex ist {person}.",
    "Die fachliche Verantwortung trägt {person}.",
    "{person} hat die Bearbeitung dieses Abschnitts geleitet.",
    "Zuständig für die Umsetzung ist {person}.",
    "Gezeichnet hat diesen Bericht {person}.",
]

CODE_TEMPLATES = [
    "Der aufgetretene Fehler ist unter der Kennung {code} dokumentiert.",
    "Die Fehlerkennung {code} wurde im System angelegt.",
    "Unter der Referenz {code} läuft die Nachverfolgung des Vorfalls.",
    "Das zugehörige Ticket trägt die Nummer {code}.",
    "Als Fehlerreferenz ist die Kennung {code} hinterlegt.",
]

MASSNAHME_TEMPLATES = [
    "Beschlossene Maßnahme: {massnahme}.",
    "Man hat sich auf {massnahme} verständigt.",
    "Festgelegt wurde {massnahme}.",
    "Das Gremium beschloss {massnahme}.",
    "Die Umsetzung erfolgt durch {massnahme}.",
]

DECOY_PERSON_TEMPLATES = [
    "Nebenbei erwähnt wurde in diesem Zusammenhang {person}.",
    "In einem anderen Kontext trat {person} in Erscheinung.",
    "{person} war an einem Vorgang außerhalb dieses Berichts beteiligt.",
    "Erwähnt wird außerdem {person}, ohne dass diese Person hier verantwortlich ist.",
]

DECOY_CODE_TEMPLATES = [
    "Der frühere Fehler {code} ist bereits behoben und wird nicht weiterverfolgt.",
    "Die Kennung {code} betrifft einen Altfall, der bereits behoben ist.",
    "Ein alter Vorfall mit der Kennung {code} ist abgeschlossen (behoben).",
    "Die Meldung {code} ist gegenstandslos, der Fehler wurde behoben.",
]

DECOY_MASSNAHME_TEMPLATES = [
    "Ein Vorschlag, {massnahme}, wurde verworfen.",
    "Die Idee von {massnahme} fand keine Zustimmung und wurde verworfen.",
    "Verworfen wurde der Antrag auf {massnahme}.",
    "Eine ähnliche Maßnahme wie {massnahme} wurde abgelehnt.",
]

FILLER_SENTENCES = [
    "Der folgende Abschnitt ist Bestandsmaterial aus der laufenden Auswertung.",
    "Es wurde vereinbart, dass alle Beteiligten den Stand dokumentieren.",
    "Die erste Auswertung ergab keine Auffälligkeiten im Relevanten.",
    "Im Berichtszeitraum wurden mehrere Vorgänge abschließend bearbeitet.",
    "Die zuständige Stelle hat die Unterlagen gesichtet und eingeordnet.",
    "Eine Rückmeldung an die betroffenen Gruppen erfolgte in dieser Runde nicht.",
    "Die Sitzung endete nach etwa vierzig Minuten ohne weitere Fragen.",
    "Protokollnotizen wurden angelegt und abgelegt.",
    "Die Frist für die Nachbetrachtung wurde auf Ende des Quartalsgesetzt.",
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


def _make_bericht(rng: random.Random) -> dict:
    """Ein einzelner Bericht: Fließtext mit drei echten Fakten und je einem Ablenker."""
    person = rng.choice(NAMES)
    code = f"E-{rng.randint(1000, 9999)}"
    massnahme = rng.choice(MEASURES)
    # Ablenker: andere Person, alter (behobener) Fehlercode, verworfene Maßnahme.
    decoy_person = rng.choice([n for n in NAMES if n != person])
    decoy_code = code
    while decoy_code == code:
        decoy_code = f"E-{rng.randint(1000, 9999)}"
    decoy_massnahme = rng.choice([m for m in MEASURES if m != massnahme])

    fact_sents = [
        rng.choice(PERSON_TEMPLATES).format(person=person),
        rng.choice(CODE_TEMPLATES).format(code=code),
        rng.choice(MASSNAHME_TEMPLATES).format(massnahme=massnahme),
        rng.choice(DECOY_PERSON_TEMPLATES).format(person=decoy_person),
        rng.choice(DECOY_CODE_TEMPLATES).format(code=decoy_code),
        rng.choice(DECOY_MASSNAHME_TEMPLATES).format(massnahme=decoy_massnahme),
    ]
    rng.shuffle(fact_sents)   # sonst stünden die echten Fakten immer vor den Ablenkern
    target = rng.randint(9200, 10800)
    sents: list[str] = []
    while len(" ".join(sents)) < target:
        sents.append(rng.choice(FILLER_SENTENCES))
    # Fakten an zufällige Stellen, mit Sicherheitsabstand zum Ende (Kürzung schneidet nur hinten).
    n = len(sents)
    positions = sorted(rng.sample(range(max(1, n - 12)), 6))
    for i, pos in enumerate(positions):
        sents.insert(pos + i, fact_sents[i])
    text = " ".join(sents)
    while len(text) > 10900:  # Platz für Absatzumbrüche lassen
        sents.pop()
        text = " ".join(sents)
    while len(text) < 9000:
        sents.append(rng.choice(FILLER_SENTENCES))
        text = " ".join(sents)
    # Fließtext leserlich machen: alle 7 Sätze ein Absatz.
    paras = [" ".join(sents[i:i + 7]) for i in range(0, len(sents), 7)]
    return {"text": "\n\n".join(paras), "person": person, "code": code,
            "massnahme": massnahme, "decoy_person": decoy_person,
            "decoy_code": decoy_code, "decoy_massnahme": decoy_massnahme}


def generate_berichte() -> list[dict]:
    """Alle 30 Berichte, deterministisch (Seed 42). Ground truth für `check`."""
    rng = random.Random(42)
    return [_make_bericht(rng) for _ in range(30)]

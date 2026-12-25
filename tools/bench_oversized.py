#!/usr/bin/env python3
"""bench_oversized — generator of the benchmark task `oversized-brief`.

Creates deterministically (seed 42) 40 meeting minutes that together span
380,000–450,000 characters (more than 64k tokens of context). Each minutes
text contains three requested facts scattered through the text: the final
person taking over, the finally agreed date and the affected subproject —
each with decoys of the same kind. The truth is never stored: the final
check and the tests recompute it with `generate_minutes()`.

Call: `bench_oversized.py [TARGET_FOLDER]` writes the task folder
(start_state/minutes/*.md and solution/result/result.json).
Python standard library only.
"""
from __future__ import annotations

import json
import random
import sys
from datetime import date, timedelta
from pathlib import Path

SEED = 42

NAMES = [
    "Alice Morgan", "Henry Carter", "Rachel Scott", "Daniel Brooks",
    "Emily Stone", "Matthew Hayes", "Charlotte Reid", "Philip Adams",
    "Laura Ross", "Sebastian White", "Nadine Foster", "Oliver Brown",
]

# Fixed, ascending date list (weekly), 16 values.
_BASE = date(2025, 1, 6)
DATE_POOL = [(_BASE + timedelta(days=7 * i)).isoformat() for i in range(16)]

# The 8 possible subprojects (noun phrases; appear verbatim in the task).
SUBPROJECTS = [
    "Data Migration",
    "User Interface",
    "API Integration",
    "Permissions Model",
    "Reporting",
    "Archiving",
    "Test Automation",
    "Documentation Portal",
]

# At least 6 variants per fact, so that a search pattern does not return all hits.
PERSON_FACT = [
    "The task is taken over by {person} in the end.",
    "{person} is responsible for the final processing.",
    "{person} was designated as the person taking over.",
    "From now on {person} bears the responsibility.",
    "The project is handed over to {person}.",
    "{person} is the finally responsible person for this topic.",
]
PERSON_DECOY = [
    "At first {person} was discussed, but did not become active.",
    "Originally {person} had been suggested; that changed.",
    "{person} was provisionally intended; the responsibility changed hands.",
    "In an earlier round the choice fell on {person}, but in the end a different decision was made.",
    "For a time {person} was in the picture; the takeover then lay elsewhere.",
    "{person} was mentioned as an earlier option, without that person receiving the task.",
]
DATE_FACT = [
    "The finally agreed date is {date_value}.",
    "The date was finally set to {date_value}.",
    "{date_value} is fixed as the binding date.",
    "The fixed date is {date_value}.",
    "An agreement was reached on the date {date_value}.",
    "In the end {date_value} was decided on as the date.",
]
DATE_DECOY = [
    "An earlier date proposal {date_value} was rejected.",
    "Originally {date_value} had been scheduled; that changed.",
    "The proposal {date_value} remained an option without effect.",
    "For a time {date_value} was named; that was not final.",
    "An initial date {date_value} existed only as an interim state.",
    "The brought-forward variant with {date_value} was abandoned.",
]
# Come AFTER the correct fact: even the last mention is no hint to the answer.
PERSON_LATE = [
    "{person} receives the minutes for information.",
    "{person} offered help, which was no longer needed.",
    "{person} was earmarked for a different project.",
    "{person} was absent, excuse noted.",
]
DATE_LATE = [
    "The next meeting takes place on {date_value}.",
    "The report to management goes out on {date_value} and concerns a different project.",
    "An alternative date on {date_value} was mentioned and then struck out again.",
    "The room is occupied on {date_value}.",
]
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")
TP_FACT = [
    "The affected subproject is {tp}.",
    "It is about the subproject {tp}.",
    "Thematically the project falls under {tp}.",
    "This topic is carried by the subproject {tp}.",
    "The measure targets {tp}.",
    "The subproject {tp} is in focus.",
]
TP_DECOY = [
    "A similarly structured subproject {tp} was not pursued further.",
    "At first {tp} was under discussion; that changed.",
    "As an aside, {tp} came up as a possibility, but was rejected.",
    "In a different context {tp} appeared, without being the topic here.",
    "The earlier idea {tp} was abandoned.",
    "{tp} was mentioned only as a peripheral topic.",
]

FILLER = [
    "The following section is existing material from the ongoing evaluation.",
    "It was agreed that all parties document the current status.",
    "The first evaluation revealed nothing notable in the relevant matters.",
    "Several matters were processed to completion during the reporting period.",
    "The responsible office reviewed the documents and classified them.",
    "No feedback to the affected groups was given in this round.",
    "The meeting ended without further questions.",
    "Minutes notes were created and filed.",
    "The deadline for the follow-up review was set to the end of the quarter.",
    "A further date for a vote was not necessary.",
    "The file management complies with the agreed regulations.",
    "There was agreement that communication should be improved.",
    "The assessment was made according to fixed criteria.",
    "Parts of the material were set aside.",
    "The responsibilities were not changed.",
    "No error was found.",
    "The file storage was reviewed.",
    "The costs were estimated as expected.",
    "The approval came from management.",
    "An interim report was not required.",
    "All the dates fit.",
    "The feedback did not arrive.",
    "Nothing was objected to.",
    "The overview was supplemented.",
    "Everything else follows from the attachments.",
]


def _deck(rng: random.Random, pool: list[str], n: int) -> list[str]:
    """n values from pool, every value occurs at least once (coverage deck)."""
    out: list[str] = []
    while len(out) < n:
        copy_dir = list(pool)
        rng.shuffle(copy_dir)
        out.extend(copy_dir)
    return out[:n]


def date_text(iso: str) -> str:
    """Written out in the text, so that a search pattern for YYYY-MM-DD finds nothing."""
    d = date.fromisoformat(iso)
    return f"{MONTHS[d.month - 1]} {d.day}, {d.year}"


def _make_minutes(rng: random.Random, person: str, date_value: str, tp: str) -> dict:
    """One minutes text: running text with three real facts and decoys before and after.

    Invariants: the first person named in the text is the decoy, the first
    date in the text is the decoy — a solution with the first person or the
    first date therefore fails.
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
        """Put the decoy before the real value (position line of the task text)."""
        i, j = facts.index(fact_entry), facts.index(decoy)
        if i < j:
            facts[i], facts[j] = facts[j], facts[i]

    _replace(s_person, s_decoy_person)   # the first-named person is the decoy
    _replace(s_date, s_decoy_date)    # the first date in the text is the decoy

    # One more decoy somewhere behind the correct fact.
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
    while len(text) > 10900:  # drop only filler, the facts stay near the front
        sents.pop()
        text = " ".join(sents)
    paragraphs = [" ".join(sents[i:i + 7]) for i in range(0, len(sents), 7)]
    return {"text": "\n\n".join(paragraphs), "person": person, "date": date_value,
            "subproject": tp, "decoy_person": decoy_person,
            "decoy_date": decoy_date, "decoy_subproject": decoy_tp}


def generate_minutes() -> list[dict]:
    """All 40 minutes, deterministic (seed 42). Ground truth for the check."""
    rng = random.Random(SEED)
    persons = _deck(rng, NAMES, 40)
    dates = _deck(rng, DATE_POOL, 40)
    topics = _deck(rng, SUBPROJECTS, 40)
    return [_make_minutes(rng, p, d, t)
            for p, d, t in zip(persons, dates, topics)]


def write_case(target: Path) -> None:
    """Write the task folder: start_state/minutes and solution/result."""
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
    print(f"OK {len(NAMES)} names, {len(DATE_POOL)} dates, {len(SUBPROJECTS)} subprojects; "
          f"40 minutes, {total} characters (texts without headers)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

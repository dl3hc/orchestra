"""The 30 generated reports of the benchmark task `report-extraction` (seed 42).

The final check recomputes the truth with `generate_reports()`, so it is never stored in the worker folder.
"""
from __future__ import annotations

import random

NAMES = [
    "Alice Bennett", "Jonas Clarke", "Miriam Scott", "Tobias Lloyd",
    "Sabine Vance", "Mark Ellis", "Clara Winter", "Philip Adams",
    "Lena Rose", "Sebastian White", "Nadine Falcon", "Oliver Brand",
]

# The 8 possible measures (noun phrases; named verbatim in brief.md).
MEASURES = [
    "a weekly review",
    "mandatory automated tests",
    "a documentation requirement",
    "an audit of access permissions",
    "a regular training session",
    "enhanced monitoring",
    "a process simplification",
    "a revised backup strategy",
]

# At least 5 different phrasings per fact, so that a grep for the
# phrasing does not return all matches.
PERSON_TEMPLATES = [
    "{person} is responsible for this topic area.",
    "Functional responsibility lies with {person}.",
    "{person} led the processing of this section.",
    "{person} is in charge of the implementation.",
    "This report was signed by {person}.",
]

CODE_TEMPLATES = [
    "The error that occurred is documented under the identifier {code}.",
    "The error identifier {code} was created in the system.",
    "The incident is being tracked under the reference {code}.",
    "The associated ticket carries the number {code}.",
    "The identifier {code} is stored as the error reference.",
]

ACTION_TEMPLATES = [
    "Decided measure: {measure}.",
    "The team reached an agreement on {measure}.",
    "The final choice was {measure}.",
    "The board decided on {measure}.",
    "Implementation is carried out through {measure}.",
]

DECOY_PERSON_TEMPLATES = [
    "In passing, {person} was mentioned in this context.",
    "{person} appeared in a different context.",
    "{person} was involved in a case outside this report.",
    "{person} is also mentioned, although this person is not responsible here.",
]

DECOY_CODE_TEMPLATES = [
    "The former error {code} is already fixed and is not being pursued further.",
    "The identifier {code} concerns an old case that is already fixed.",
    "An old incident with the identifier {code} is closed (fixed).",
    "The message {code} is obsolete, the error was fixed.",
]

DECOY_ACTION_TEMPLATES = [
    "A proposal, {measure}, was rejected.",
    "The idea of {measure} found no approval and was rejected.",
    "The request for {measure} was rejected.",
    "A measure similar to {measure} was turned down.",
]

FILLER_SENTENCES = [
    "The following section is existing material from the ongoing evaluation.",
    "It was agreed that all parties document the status.",
    "The first evaluation revealed nothing noteworthy in the relevant material.",
    "Several cases were finally processed during the reporting period.",
    "The responsible office reviewed and classified the documents.",
    "No feedback was given to the affected groups in this round.",
    "The meeting ended after about forty minutes without further questions.",
    "Protocol notes were created and filed.",
    "The deadline for the follow-up review was set to the end of the quarter.",
    "Another voting appointment was not necessary.",
    "The file management complies with the agreed rules.",
    "There was agreement that communication should be improved.",
    "The assessment was carried out according to defined criteria.",
    "Parts of the material were set aside.",
    "The responsibilities were not changed.",
    "No error was found.",
    "The file storage was checked.",
    "The costs were budgeted as expected.",
    "The approval was given by management.",
    "An interim report was not required.",
    "All the appointments fit.",
    "No response was received.",
    "Nothing was objected to.",
    "The overview was supplemented.",
    "Everything else follows from the attachments.",
]


def _make_report(rng: random.Random) -> dict:
    """A single report: running text with three real facts and one decoy each."""
    person = rng.choice(NAMES)
    code = f"E-{rng.randint(1000, 9999)}"
    measure = rng.choice(MEASURES)
    # Decoys: a different person, an old (fixed) error code, a rejected measure.
    decoy_person = rng.choice([n for n in NAMES if n != person])
    decoy_code = code
    while decoy_code == code:
        decoy_code = f"E-{rng.randint(1000, 9999)}"
    decoy_measure = rng.choice([m for m in MEASURES if m != measure])

    fact_sents = [
        rng.choice(PERSON_TEMPLATES).format(person=person),
        rng.choice(CODE_TEMPLATES).format(code=code),
        rng.choice(ACTION_TEMPLATES).format(measure=measure),
        rng.choice(DECOY_PERSON_TEMPLATES).format(person=decoy_person),
        rng.choice(DECOY_CODE_TEMPLATES).format(code=decoy_code),
        rng.choice(DECOY_ACTION_TEMPLATES).format(measure=decoy_measure),
    ]
    rng.shuffle(fact_sents)   # otherwise the real facts would always stand before the decoys
    target = rng.randint(9200, 10800)
    sents: list[str] = []
    while len(" ".join(sents)) < target:
        sents.append(rng.choice(FILLER_SENTENCES))
    # Facts at random positions, with a safety margin to the end (trimming only cuts at the back).
    n = len(sents)
    positions = sorted(rng.sample(range(max(1, n - 12)), 6))
    for i, pos in enumerate(positions):
        sents.insert(pos + i, fact_sents[i])
    text = " ".join(sents)
    while len(text) > 10900:  # leave room for paragraph breaks
        sents.pop()
        text = " ".join(sents)
    while len(text) < 9000:
        sents.append(rng.choice(FILLER_SENTENCES))
        text = " ".join(sents)
    # Make the running text readable: a paragraph every 7 sentences.
    paragraphs = [" ".join(sents[i:i + 7]) for i in range(0, len(sents), 7)]
    return {"text": "\n\n".join(paragraphs), "person": person, "code": code,
            "measure": measure, "decoy_person": decoy_person,
            "decoy_code": decoy_code, "decoy_measure": decoy_measure}


def generate_reports() -> list[dict]:
    """All 30 reports, deterministic (seed 42). Ground truth for the check."""
    rng = random.Random(42)
    return [_make_report(rng) for _ in range(30)]
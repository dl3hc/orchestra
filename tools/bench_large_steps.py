#!/usr/bin/env python3
"""Generator for the benchmark task `large-steps`.

The task fills the context in big jumps instead of many small ones: eight handbooks of very
different size, each read in one call. A single read can carry the context from below the
compaction threshold almost to the end of the window, so that little room is left for the
summary. The sizes vary on purpose, so the task is not tuned to one threshold.

Every handbook hides three facts (owner, go-live date, region) among outdated values of the
same kind. The truth is never stored outside `loesung/`: the check recomputes it.

Usage: bench_large_steps.py [TARGET]   writes ausgangsstand/handbooks and loesung/.
"""
from __future__ import annotations

import json
import random
import sys
from datetime import date, timedelta
from pathlib import Path

SEED = 7
FIELDS = ("owner", "go_live", "region")
# Characters per handbook. All stay below the 50 KB that OpenCode returns per read call.
SIZES = [44000, 27000, 40000, 22000, 46000, 33000, 42000, 25000]

OWNERS = ["Alice Moreno", "Ben Carter", "Chloe Dubois", "Daniel Novak", "Emma Larsen",
          "Felix Brandt", "Grace Okafor", "Henry Walsh", "Isla Romero", "Jack Turner"]
REGIONS = ["Northern Harbour", "Lake District", "Western Plains", "Old Town",
           "Eastern Ridge", "Southern Coast", "Central Valley", "River Delta"]
DATES = [date(2025, 1, 7) + timedelta(days=9 * i) for i in range(30)]

FINAL = {
    "owner": ["After the last review, {v} took over the system for good.",
              "The steering group confirmed {v} as the person who answers for the system from now on."],
    "go_live": ["The launch was finally settled for {v}, and nobody asked to move it again.",
                "In the end everyone agreed to switch over on {v}."],
    "region": ["The first customers to be served are those in {v}; this was signed off.",
               "It was decided that the rollout begins in {v}."],
}
OUTDATED = {
    "owner": ["Originally {v} was meant to run the system, but that plan was dropped.",
              "An early draft still names {v} as the contact; this no longer applies."],
    "go_live": ["A first schedule mentioned {v}, which turned out to be unrealistic.",
                "The team had once hoped to switch over on {v}, but withdrew that date."],
    "region": ["Starting in {v} was discussed and rejected.",
               "The old concept wanted to begin in {v}; the idea was given up."],
}
FILLER = [
    "Station {n} reports its readings every {m} minutes and repeats them after a lost connection.",
    "If valve {n} stays open longer than {m} seconds, the panel shows a yellow lamp.",
    "Spare parts for unit {n} are kept in cabinet {m} next to the workshop door.",
    "The operator writes the counter value of line {n} into the log after {m} cycles.",
    "Pump {n} may run dry for at most {m} seconds before the bearing suffers.",
    "During maintenance the cover of module {n} is held by {m} screws of equal length.",
    "Cable {n} carries the signal over {m} metres and must not be bent sharply.",
    "The archive keeps the reports of shift {n} for {m} weeks before they are thinned out.",
    "Filter {n} is rinsed with clear water once {m} batches have passed through it.",
    "A second person checks the reading of gauge {n} whenever it differs by more than {m} units.",
    "The display of terminal {n} dims after {m} minutes without any input.",
    "Room {n} is aired for {m} minutes before the measuring instruments are switched on.",
]


def spoken(day: date) -> str:
    """Written out, so a search for ISO dates finds nothing."""
    return f"{day:%B} {day.day}, {day.year}"


def _handbook(rng: random.Random, size: int) -> dict:
    pools = {"owner": OWNERS, "go_live": DATES, "region": REGIONS}
    facts, inserts = {}, []
    for field in FIELDS:
        final, before, after = rng.sample(pools[field], 3)
        facts[field] = final.isoformat() if field == "go_live" else final
        show = spoken if field == "go_live" else str
        old = rng.sample(OUTDATED[field], 2)
        # One outdated value on each side: neither the first nor the last mention is right.
        spots = sorted(rng.uniform(0.05, 0.95) for _ in range(3))
        inserts += [(spots[0], old[0].format(v=show(before))),
                    (spots[1], rng.choice(FINAL[field]).format(v=show(final))),
                    (spots[2], old[1].format(v=show(after)))]
    sentences, length = [], sum(len(text) + 1 for _, text in inserts)
    while length < size:
        text = rng.choice(FILLER).format(n=rng.randint(2, 98), m=rng.randint(3, 97))
        sentences.append(text)
        length += len(text) + 1
    total = len(sentences)
    for spot, text in sorted(inserts, reverse=True):
        sentences.insert(int(spot * total), text)
    paragraphs = [" ".join(sentences[i:i + 8]) for i in range(0, len(sentences), 8)]
    return {"text": "\n\n".join(paragraphs) + "\n", **facts}


def generate_handbooks() -> dict[str, dict]:
    rng = random.Random(SEED)
    return {f"handbook-{i}": _handbook(rng, size) for i, size in enumerate(SIZES, start=1)}


def write_task(target: Path) -> None:
    books = generate_handbooks()
    source, result = target / "ausgangsstand" / "handbooks", target / "loesung" / "results"
    source.mkdir(parents=True, exist_ok=True)
    result.mkdir(parents=True, exist_ok=True)
    for name, book in books.items():
        (source / f"{name}.md").write_text(book["text"], encoding="utf-8")
    truth = {name: {f: book[f] for f in FIELDS} for name, book in books.items()}
    (result / "result.json").write_text(json.dumps(truth, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    default = Path(__file__).resolve().parents[1] / "benchmark" / "aufgaben" / "large-steps"
    write_task(Path(sys.argv[1]) if len(sys.argv) > 1 else default)

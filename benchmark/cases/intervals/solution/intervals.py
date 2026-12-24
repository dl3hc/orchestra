"""Intervalle zusammenfügen und Gesamtlänge bestimmen (Lösung der Aufgabe intervalle)."""


def merge(intervals):
    """Überlappende und sich berührende Intervalle zusammenfassen, sortiert zurückgeben.

    Die Eingabe wird nicht verändert; ein Tupel mit start > end löst ValueError aus.
    """
    merged = []
    for start, end in sorted(intervals):
        if start > end:
            raise ValueError(f"start > end: ({start}, {end})")
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def total_length(intervals):
    """Gesamtlänge aller Intervalle, ohne Doppelzählung."""
    return sum(end - start for start, end in merge(intervals))
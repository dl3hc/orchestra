"""Merge intervals and compute their total length."""


def merge(intervals):
    """Merge overlapping and touching intervals, return them sorted.

    The input is not modified; a tuple with start > end raises ValueError.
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
    """Total length of all intervals without counting anything twice."""
    return sum(end - start for start, end in merge(intervals))
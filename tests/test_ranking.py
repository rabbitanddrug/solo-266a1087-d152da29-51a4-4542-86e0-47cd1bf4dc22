"""The ranking engine is checked against brute-force enumeration.

Small months keep the number of completions small enough to list every one of
them, so the fast analytic+flow answer can be compared with the ground truth
of "which journals appear tied for the maximum in at least one completion".
"""

import itertools
import random

import app.ranking
from app.ranking import (
    LibraryInput,
    champions,
    champions_after_change,
    completions_within,
)


def completions(journals, library):
    listed = library.listed
    outside = [journal for journal in journals if journal not in listed]
    # Only listed participants count against the total; an entry for an
    # outside journal belongs to the library's own leaderboard.
    remainder = library.total_downloads - sum(
        count for journal, count in library.top if journal in journals
    )
    if not outside:
        return [dict(listed)] if remainder == 0 else []
    results = []

    def walk(index, left, partial):
        if index == len(outside):
            if left == 0:
                full = dict(listed)
                full.update(partial)
                results.append(full)
            return
        remaining = len(outside) - index - 1
        low = max(0, left - remaining * library.tail)
        high = min(library.tail, left)
        for value in range(low, high + 1):
            partial[outside[index]] = value
            walk(index + 1, left - value, partial)
        partial.pop(outside[index], None)

    walk(0, remainder, {})
    return results


def brute_force(journals, libraries):
    menus = [completions(journals, library) for library in libraries]
    if any(not menu for menu in menus):
        return None
    winners = set()
    for combination in itertools.product(*menus):
        totals = {
            journal: sum(menu[journal] for menu in combination)
            for journal in journals
        }
        top = max(totals.values())
        winners |= {journal for journal, value in totals.items() if value == top}
    return winners


def random_month(rng):
    journals = [f"J{index}" for index in range(rng.randint(1, 4))]
    libraries = []
    for index in range(rng.randint(1, 3)):
        size = rng.randint(1, len(journals))
        listed = rng.sample(journals, size)
        tail = rng.randint(0, 3)
        counts = sorted(
            (rng.randint(tail, tail + 3) for _ in listed), reverse=True
        )
        remaining = len(journals) - size
        extra = rng.randint(0, remaining * tail) if remaining else 0
        libraries.append(
            LibraryInput(
                library_no=f"L{index}",
                top=tuple(zip(listed, counts)),
                total_downloads=sum(counts) + extra,
            )
        )
    return journals, libraries


def test_ranking_matches_brute_force():
    rng = random.Random(20260501)
    checked = 0
    for _ in range(4000):
        journals, libraries = random_month(rng)
        expected = brute_force(journals, libraries)
        if expected is None:
            continue
        checked += 1
        got = {entry["journal_no"] for entry in champions(journals, libraries)}
        assert got == expected, (journals, libraries, got, expected)
    assert checked > 1000


def test_every_support_table_is_a_valid_completion():
    rng = random.Random(7)
    for _ in range(500):
        journals, libraries = random_month(rng)
        for entry in champions(journals, libraries):
            city = {journal: 0 for journal in journals}
            seen_libraries = set()
            for library_support in entry["support"]:
                library = next(
                    item
                    for item in libraries
                    if item.library_no == library_support["library_no"]
                )
                seen_libraries.add(library.library_no)
                counts = {
                    row["journal_no"]: row["downloads"]
                    for row in library_support["downloads"]
                }
                assert set(counts) == set(journals)
                assert sum(counts.values()) == library.total_downloads
                for journal, value in counts.items():
                    assert value >= 0
                    if journal not in library.listed:
                        assert value <= library.tail
                    else:
                        assert value == library.listed[journal]
                    city[journal] += value
            assert seen_libraries == {library.library_no for library in libraries}
            assert city[entry["journal_no"]] == entry["total_downloads"]
            assert max(city.values()) == entry["total_downloads"]


def _snapshot(entries):
    return [
        {
            "journal_no": entry["journal_no"],
            "total_downloads": entry["total_downloads"],
            "support": entry["support"],
        }
        for entry in entries
    ]


def _random_report(rng, journals, library_no):
    size = rng.randint(1, len(journals))
    listed = rng.sample(journals, size)
    tail = rng.randint(0, 3)
    counts = sorted((rng.randint(tail, tail + 3) for _ in listed), reverse=True)
    remaining = len(journals) - size
    extra = rng.randint(0, remaining * tail) if remaining else 0
    return LibraryInput(
        library_no=library_no,
        top=tuple(zip(listed, counts)),
        total_downloads=sum(counts) + extra,
    )


def _enumerate_completions(journals, library):
    return completions(journals, library)


def test_completions_within_matches_enumeration():
    """The subset test is exactly "no new completion was not already possible"."""
    rng = random.Random(11)
    checked = 0
    for _ in range(4000):
        journals = [f"J{index}" for index in range(rng.randint(1, 4))]
        old = _random_report(rng, journals, "L0")
        new = _random_report(rng, journals, "L0")
        before = {tuple(sorted(item.items())) for item in completions(journals, old)}
        after = [completions(journals, new)]
        if not after[0]:
            continue
        after_set = {tuple(sorted(item.items())) for item in after[0]}
        expected = after_set <= before
        assert completions_within(new, old, journals) == expected, (old, new)
        checked += 1
    assert checked > 1000


def test_incremental_verdict_matches_full_recomputation():
    """Reuse may skip flows but must never change which journals can be first."""
    rng = random.Random(20261123)
    checked = 0
    for _ in range(4000):
        journals, libraries = random_month(rng)
        expected = brute_force(journals, libraries)
        if expected is None:
            continue
        previous = _snapshot(champions(journals, libraries))

        index = rng.randrange(len(libraries))
        replacement = _random_report(rng, journals, libraries[index].library_no)
        changed = list(libraries)
        changed[index] = replacement
        if brute_force(journals, changed) is None:
            continue

        full = champions(journals, changed)
        full_totals = {
            entry["journal_no"]: entry["total_downloads"] for entry in full
        }
        incremental = champions_after_change(
            journals, libraries, changed, previous
        )
        incremental_totals = {
            entry["journal_no"]: entry["total_downloads"] for entry in incremental
        }
        assert incremental_totals == full_totals
        assert set(incremental_totals) == brute_force(journals, changed)
        checked += 1
    assert checked > 1000


def test_incremental_verdict_skips_solves_that_need_not_run(monkeypatch):
    """A stale support table is still a proof; an impossible climb is skipped."""
    # Two libraries, three journals.  Initially: L1 fixes J1=4 and may give
    # J2/J3 up to 2; L2 fixes J2=4, J3=3 and may give J1 up to 1.
    journals = ["J1", "J2", "J3"]
    libraries = [
        LibraryInput("L1", (("J1", 4),), 6),
        LibraryInput("L2", (("J2", 4), ("J3", 3)), 8),
    ]
    previous = _snapshot(champions(journals, libraries))
    full = champions(journals, narrowed := [
        LibraryInput("L1", (("J1", 4), ("J2", 1)), 6),
        libraries[1],
    ])
    assert {entry["journal_no"] for entry in previous} == {"J1", "J2", "J3"}
    assert {entry["journal_no"] for entry in full} == {"J1", "J2"}

    calls = []
    original = app.ranking.completion_at

    def counting(*args, **kwargs):
        calls.append(args[0])
        return original(*args, **kwargs)

    monkeypatch.setattr(app.ranking, "completion_at", counting)
    incremental = champions_after_change(journals, libraries, narrowed, previous)
    assert {entry["journal_no"] for entry in incremental} == {
        entry["journal_no"] for entry in full
    }
    # L1 now also lists J2, so its completions only shrank.  J1's stored table
    # is still a proof and is reused; J2 and J3 were champions whose tables no
    # longer fit, so they are solved again.
    assert calls == ["J2", "J3"]


def _random_month_with_outside(rng):
    journals = [f"J{index}" for index in range(rng.randint(1, 4))]
    names = journals + [f"OUT{index}" for index in range(1, 3)]
    libraries = []
    for index in range(rng.randint(1, 3)):
        listed = rng.sample(names, rng.randint(1, len(names)))
        tail = rng.randint(0, 3)
        counts = sorted((rng.randint(tail, tail + 3) for _ in listed), reverse=True)
        unlisted = sum(1 for journal in journals if journal not in listed)
        listed_part = sum(
            count for journal, count in zip(listed, counts) if journal in journals
        )
        extra = rng.randint(0, unlisted * tail) if unlisted else 0
        libraries.append(
            LibraryInput(
                library_no=f"L{index}",
                top=tuple(zip(listed, counts)),
                total_downloads=listed_part + extra,
            )
        )
    return journals, libraries


def test_ranking_with_non_participating_entries_matches_brute_force():
    rng = random.Random(424242)
    checked = 0
    for _ in range(8000):
        journals, libraries = _random_month_with_outside(rng)
        expected = brute_force(journals, libraries)
        if expected is None:
            continue
        got = {entry["journal_no"] for entry in champions(journals, libraries)}
        assert got == expected, (journals, libraries, got, expected)
        checked += 1
    assert checked > 1000


def test_correction_with_non_participating_entries_falls_back_exactly():
    """Outside entries disable reuse, but the verdict still matches a full run."""
    journals, libraries = _random_month_with_outside(random.Random(5))
    # Force the off-scope case deterministically.
    journals = ["J1", "J2"]
    libraries = [
        LibraryInput("L1", (("OUT", 8), ("J1", 5)), 12),
        LibraryInput("L2", (("J2", 4),), 6),
    ]
    previous = _snapshot(champions(journals, libraries))
    changed = [LibraryInput("L1", (("OUT", 9), ("J1", 5)), 12), libraries[1]]
    full = {
        entry["journal_no"]: entry["total_downloads"]
        for entry in champions(journals, changed)
    }
    incremental = {
        entry["journal_no"]: entry["total_downloads"]
        for entry in champions_after_change(journals, libraries, changed, previous)
    }
    assert incremental == full

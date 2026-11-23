"""Exactly how far each journal can go once every library has filled in.

Inside one library the leaderboard counts of the participating journals are
fixed.  The downloads left over (``total_downloads`` minus the leaderboard sum)
are spread over the participating journals the library did not list, each
between zero and the tail count, and every such split is allowed.  Hence one
unlisted journal can take at most ``min(tail, remainder)``, the others still
fit because their minimum is zero.  Leaderboard entries for journals outside
the month's scope belong to the library's own ranking; they are kept in its
report but take no part in the city-wide fill.

So a journal's best city-wide total is the sum of its fixed counts plus that
maximum in every library that did not list it.  A journal can be number one
(ties included) when some completion keeps every journal at or below a bar it
can itself reach.  Whether that completion exists is decided by one max-flow
per journal, never by enumerating the completions one by one.
"""

from __future__ import annotations

import json
import sqlite3
from collections import deque
from dataclasses import dataclass
from typing import Iterable

from .db import utc_now
from .periods import journals_of


@dataclass(frozen=True)
class LibraryInput:
    library_no: str
    top: tuple[tuple[str, int], ...]
    total_downloads: int

    @property
    def listed(self) -> dict[str, int]:
        return dict(self.top)

    @property
    def tail(self) -> int:
        """The leaderboard's last count; the cap for every unlisted journal."""
        return self.top[-1][1]

    @property
    def remainder(self) -> int:
        """Downloads left after the whole leaderboard, when all entries are in scope."""
        return self.total_downloads - sum(count for _, count in self.top)


def participant_total(library: LibraryInput, journals: list[str]) -> int:
    """The library's downloads for the journals under review.

    ``total_downloads`` already covers only the participating journals: an
    entry for an outside journal is kept in the library's own leaderboard but
    neither adds to nor reduces this total.
    """
    return library.total_downloads


def participant_remainder(library: LibraryInput, journals: list[str]) -> int:
    """Downloads to spread over the participating journals the library omitted."""
    scope = set(journals)
    return participant_total(library, journals) - sum(
        count for journal, count in library.top if journal in scope
    )


class FlowError(RuntimeError):
    """A completion produced by the flow did not add up or left the tail range."""


class _Dinic:
    """Dinic max-flow on a tiny graph (<= 8 libraries, <= 30 journals)."""

    __slots__ = ("size", "graph")

    def __init__(self, size: int) -> None:
        self.size = size
        self.graph: list[list[list[int]]] = [[] for _ in range(size)]

    def add_edge(self, source: int, target: int, capacity: int) -> None:
        forward = [target, capacity, len(self.graph[target])]
        backward = [source, 0, len(self.graph[source])]
        self.graph[source].append(forward)
        self.graph[target].append(backward)

    def max_flow(self, source: int, sink: int) -> int:
        flow = 0
        while True:
            level = [-1] * self.size
            level[source] = 0
            queue = deque([source])
            while queue:
                node = queue.popleft()
                for target, capacity, _ in self.graph[node]:
                    if capacity > 0 and level[target] < 0:
                        level[target] = level[node] + 1
                        queue.append(target)
            if level[sink] < 0:
                return flow
            cursor = [0] * self.size

            def push(node: int, limit: int) -> int:
                if node == sink:
                    return limit
                while cursor[node] < len(self.graph[node]):
                    edge = self.graph[node][cursor[node]]
                    target, capacity, reverse = edge
                    if capacity > 0 and level[target] == level[node] + 1:
                        amount = push(target, min(limit, capacity))
                        if amount:
                            edge[1] -= amount
                            self.graph[target][reverse][1] += amount
                            return amount
                    cursor[node] += 1
                return 0

            while True:
                amount = push(source, 1 << 60)
                if not amount:
                    break
                flow += amount


def best_totals(
    libraries: Iterable[LibraryInput], journals: list[str]
) -> dict[str, int]:
    """The largest total each journal can reach, per journal independently.

    A journal outside the month's scope never reaches it; a leaderboard entry
    naming one is simply not fixed into any participant's total.
    """
    best = {journal: 0 for journal in journals}
    for library in libraries:
        listed = library.listed
        room = min(library.tail, participant_remainder(library, journals))
        for journal in journals:
            best[journal] += listed.get(journal, room)
    return best


def completion_at(
    winner: str,
    bar: int,
    libraries: list[LibraryInput],
    journals: list[str],
) -> list[dict[str, object]] | None:
    """Fill in every library so ``winner`` hits ``bar`` and nobody beats it.

    The winner takes its maximum in every library that did not list it -- the
    only way to reach its best total, and enough for a tie.  That library's
    remaining downloads then flow to the other unlisted journals.  The rest is
    feasibility of a capped transportation problem: source -> library (the
    library remainder), library -> unlisted journal (tail), journal -> sink
    (headroom between the fixed counts and the bar).  Saturating the source
    proves a completion exists, and the flow itself is the supporting table.
    """
    fixed = {journal: 0 for journal in journals}
    for library in libraries:
        listed = library.listed
        for journal in journals:
            fixed[journal] += listed.get(journal, 0)

    headroom = {journal: bar - fixed[journal] for journal in journals}
    if any(value < 0 for value in headroom.values()):
        return None

    grants: list[int] = []
    for library in libraries:
        remainder = participant_remainder(library, journals)
        if winner in library.listed:
            grants.append(remainder)
        else:
            maximum = min(library.tail, remainder)
            fixed[winner] += maximum
            grants.append(remainder - maximum)
    if fixed[winner] != bar:
        return None

    slot = {journal: index for index, journal in enumerate(journals)}
    journal_base = 1 + len(libraries)
    source = 0
    sink = journal_base + len(journals)
    network = _Dinic(sink + 1)

    demand = 0
    for index, library in enumerate(libraries):
        node = 1 + index
        network.add_edge(source, node, grants[index])
        demand += grants[index]
        for journal in journals:
            if journal in library.listed or journal == winner:
                continue
            network.add_edge(node, journal_base + slot[journal], library.tail)
    for journal in journals:
        network.add_edge(journal_base + slot[journal], sink, headroom[journal])

    if network.max_flow(source, sink) != demand:
        return None

    support: list[dict[str, object]] = []
    for index, library in enumerate(libraries):
        counts = {journal: 0 for journal in journals}
        counts.update(
            {journal: count for journal, count in library.top if journal in counts}
        )
        remainder = participant_remainder(library, journals)
        counts[winner] = library.listed.get(winner, min(library.tail, remainder))
        node = 1 + index
        for edge in network.graph[node]:
            target = edge[0]
            if journal_base <= target < journal_base + len(journals):
                used = network.graph[target][edge[2]][1]
                if used:
                    counts[journals[target - journal_base]] = used
        if sum(counts.values()) != participant_total(library, journals):
            raise FlowError(
                f"completion for library {library.library_no} misses its total"
            )
        support.append(
            {
                "library_no": library.library_no,
                "downloads": [
                    {"journal_no": journal, "downloads": counts[journal]}
                    for journal in journals
                ],
            }
        )
    return support


def champions(
    journals: list[str], libraries: list[LibraryInput]
) -> list[dict[str, object]]:
    """Every journal that can rank first, ties included, with one support table.

    The bar is each journal's own best total, so a journal below the city-wide
    maximum can still be first when the strongest rival is held down to the
    same value.  Every journal is therefore tested, not just the bound leaders.
    """
    best = best_totals(libraries, journals)
    found: list[dict[str, object]] = []
    for journal in journals:
        support = completion_at(journal, best[journal], libraries, journals)
        if support is None:
            continue
        found.append(
            {
                "journal_no": journal,
                "total_downloads": best[journal],
                "support": support,
            }
        )
    return found


def _ranges(
    library: LibraryInput, journals: list[str]
) -> dict[str, tuple[int, int]]:
    """The values one library may put on each participating journal.

    A listed journal is fixed; an unlisted one ranges from zero to the tail.
    """
    listed = library.listed
    return {
        journal: (listed[journal], listed[journal])
        if journal in listed
        else (0, library.tail)
        for journal in journals
    }


def completions_within(
    new: LibraryInput, old: LibraryInput, journals: list[str]
) -> bool:
    """Whether every completion the new report allows was also allowed before.

    Only the changed library matters: the other libraries keep their reports,
    so the month's completion set shrinks exactly when this one's does.  A
    library's completions are a box cut by one sum constraint (the participant
    total), so the values a single journal can take form an interval.  The new
    set sits inside the old one exactly when the totals agree and every new
    interval lies within the old range for that journal.
    """
    new_target = participant_total(new, journals)
    if new_target != participant_total(old, journals):
        return False

    new_ranges = _ranges(new, journals)
    old_ranges = _ranges(old, journals)
    low_sum = sum(low for low, _ in new_ranges.values())
    high_sum = sum(high for _, high in new_ranges.values())
    if not low_sum <= new_target <= high_sum:
        return False

    for journal in journals:
        new_low, new_high = new_ranges[journal]
        old_low, old_high = old_ranges[journal]
        # Values this journal can take while the others still absorb the rest.
        low = max(new_low, new_target - (high_sum - new_high))
        high = min(new_high, new_target - (low_sum - new_low))
        if low > high or low < old_low or high > old_high:
            return False
    return True


def _support_fits(
    support: list[dict[str, object]],
    libraries: list[LibraryInput],
    journals: list[str],
) -> bool:
    """Whether a stored support table is a legal completion of these reports."""
    scope = set(journals)
    rows: dict[str, dict[str, object]] = {}
    for row in support:
        name = row.get("library_no")
        if name in rows:
            return False
        rows[name] = row
    if set(rows) != {library.library_no for library in libraries}:
        return False

    for library in libraries:
        row = rows[library.library_no]
        counts: dict[str, object] = {}
        for entry in row.get("downloads", []):
            journal = entry.get("journal_no")
            if journal not in scope or journal in counts:
                return False
            counts[journal] = entry.get("downloads")
        if set(counts) != scope:
            return False

        listed = library.listed
        for journal in journals:
            value = counts[journal]
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                return False
            if journal in listed:
                if value != listed[journal]:
                    return False
            elif value > library.tail:
                return False

        if sum(counts.values()) != participant_total(library, journals):
            return False
    return True


def _support_keeps_champion(
    support: list[dict[str, object]],
    libraries: list[LibraryInput],
    journals: list[str],
    journal: str,
    total: int,
) -> bool:
    """Whether the stored table still proves ``journal`` first at ``total``."""
    if not _support_fits(support, libraries, journals):
        return False
    city = {name: 0 for name in journals}
    for row in support:
        for entry in row["downloads"]:
            city[entry["journal_no"]] += entry["downloads"]
    return city[journal] == total and max(city.values()) == total


def champions_after_change(
    journals: list[str],
    before: list[LibraryInput],
    after: list[LibraryInput],
    previous: list[dict[str, object]],
) -> list[dict[str, object]]:
    """Recompute a completed month after one library replaced its report.

    The stored verdict is reused wherever it is still a proof.  A journal's
    old support table is kept -- and its max-flow skipped -- when the table is
    still a legal completion of the new reports and still puts that journal at
    its own best reachable total.  For journals that were not first before, it
    is enough that the new report allows no completion the old one did not:
    then no such journal can have climbed to the top, so its flow is skipped
    too.  Everything else is settled exactly as on a first calculation.

    Reuse is only considered while every old and new leaderboard names just
    the participating journals; any other correction recalculates the month.
    The caller passes the reports and the verdict that were current when the
    change started, so back-to-back and concurrent corrections each build on
    the state they actually replaced.
    """
    if not previous:
        return champions(journals, after)
    if [library.library_no for library in before] != [
        library.library_no for library in after
    ]:
        return champions(journals, after)

    changed = [
        index
        for index, (old, new) in enumerate(zip(before, after))
        if old != new
    ]
    if len(changed) > 1:
        return champions(journals, after)

    scope = set(journals)
    for library in [*before, *after]:
        if any(journal not in scope for journal, _ in library.top):
            return champions(journals, after)

    within = not changed or completions_within(
        after[changed[0]], before[changed[0]], journals
    )

    best = best_totals(after, journals)
    old_by_journal = {entry["journal_no"]: entry for entry in previous}
    found: list[dict[str, object]] = []
    for journal in journals:
        old = old_by_journal.get(journal)
        if old is not None:
            total = old["total_downloads"]
            if total == best[journal] and _support_keeps_champion(
                old["support"], after, journals, journal, total
            ):
                found.append(
                    {
                        "journal_no": journal,
                        "total_downloads": total,
                        "support": old["support"],
                    }
                )
                continue
        elif within:
            # The correction only removed completions, so a journal that was
            # not first before cannot be first now.
            continue

        support = completion_at(journal, best[journal], after, journals)
        if support is None:
            continue
        found.append(
            {
                "journal_no": journal,
                "total_downloads": best[journal],
                "support": support,
            }
        )
    return found


def load_library_inputs(
    connection: sqlite3.Connection, period: str
) -> tuple[list[str], list[LibraryInput]]:
    journals = journals_of(connection, period)
    libraries: list[LibraryInput] = []
    for row in connection.execute(
        "SELECT * FROM reports WHERE period = ? ORDER BY library_no", (period,)
    ):
        payload = json.loads(row["top_json"])
        libraries.append(
            LibraryInput(
                library_no=row["library_no"],
                top=tuple((journal, count) for journal, count in payload["top"]),
                total_downloads=payload["total_downloads"],
            )
        )
    return journals, libraries


def save_results(
    connection: sqlite3.Connection, period: str, verdicts: list[dict[str, object]]
) -> None:
    now = utc_now()
    connection.execute("DELETE FROM results WHERE period = ?", (period,))
    connection.executemany(
        "INSERT INTO results (period, journal_no, total_downloads, support_json,"
        " computed_at) VALUES (?, ?, ?, ?, ?)",
        [
            (
                period,
                verdict["journal_no"],
                verdict["total_downloads"],
                json.dumps(verdict["support"], separators=(",", ":")),
                now,
            )
            for verdict in verdicts
        ],
    )


def load_results(connection: sqlite3.Connection, period: str) -> list[dict[str, object]]:
    return [
        {
            "journal_no": row["journal_no"],
            "total_downloads": row["total_downloads"],
            "support": json.loads(row["support_json"]),
        }
        for row in connection.execute(
            "SELECT * FROM results WHERE period = ? ORDER BY journal_no", (period,)
        )
    ]

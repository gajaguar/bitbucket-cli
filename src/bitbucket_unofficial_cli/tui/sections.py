from __future__ import annotations

from typing import TYPE_CHECKING
from typing import Final

from rich.text import Text

from bitbucket_unofficial_cli.services.inbox import SECTIONS
from bitbucket_unofficial_cli.services.inbox import apply_filters
from bitbucket_unofficial_cli.services.inbox import section
from bitbucket_unofficial_cli.tui.i18n import _

if TYPE_CHECKING:
    from collections.abc import Iterable
    from collections.abc import Sequence
    from collections.abc import Set as AbstractSet
    from datetime import datetime

    from bitbucket_unofficial_cli.services.inbox import InboxFilters
    from bitbucket_unofficial_cli.services.inbox import InboxRow

type Entry = tuple[str, tuple[str | Text, ...]]  # pylint: disable=gajaguar-module-const-naming

COLUMNS: Final = ("#", "Title", "Age", "Thr", "Reviewers", "CI")
HEADER: Final = "section:"
TITLES: Final = {"review": _("TO REVIEW"), "yours": _("YOURS"), "closed": _("RECENTLY CLOSED")}
FOLDED: Final = frozenset({"closed"})
CI_MARKS: Final = {"SUCCESSFUL": "✓", "FAILED": "✗", "INPROGRESS": "…", "STOPPED": "■"}
REVIEW_MARKS: Final = {"approved": "✓", "changes_requested": "~"}
FILTER_KEYS: Final = {"m": "needs_my_review", "b": "successful_builds", "t": "tasks_resolved", "d": "exclude_drafts"}
FILTER_LABELS: Final = {
    "needs_my_review": _("my-review"),
    "successful_builds": _("builds✓"),
    "tasks_resolved": _("tasks"),
    "exclude_drafts": _("no-drafts"),
}
PREFIXES: Final = frozenset({"space", "space f", "z"})
HINTS: Final = {
    "space": _("Space: f filters"),
    "space f": _("Space f: m my-review · b builds · t tasks · d no-drafts"),
    "z": _("z: a fold"),
}
_MINUTE: Final = 60
_HOUR: Final = 60 * _MINUTE
_DAY: Final = 24 * _HOUR
_MONTH: Final = 30 * _DAY
_UNITS: Final = ((_HOUR, _MINUTE, "m"), (_DAY, _HOUR, "h"), (_MONTH, _DAY, "d"))


def age(updated: datetime | None, now: datetime) -> str:
    if updated is None:
        return ""
    seconds = max(int((now - updated).total_seconds()), 0)
    return next(
        (f"{seconds // unit}{label}" for limit, unit, label in _UNITS if seconds < limit), f"{seconds // _MONTH}mo"
    )


def initials(name: str) -> str:
    words = name.split()
    return ("".join(word[0] for word in words[:2]) if len(words) > 1 else name[:2]).upper()


def reviewers(row: InboxRow) -> str:
    states = row.reviewer_states + ("",) * len(row.reviewers)
    return " ".join(
        REVIEW_MARKS.get(state, "") + initials(name) for name, state in zip(row.reviewers, states, strict=False)
    )


def ci_mark(build: str) -> str:
    return CI_MARKS.get(build, "·")


def header(name: str, count: int, *, folded: bool) -> str:
    return f"{'▸' if folded else '▾'} {TITLES[name]} · {count}"


def row_key(row: InboxRow) -> str:
    return f"{row.repository}#{row.id}"


def cells(row: InboxRow, now: datetime) -> tuple[str, ...]:
    title = f"{_('draft')} {row.title}" if row.draft else row.title
    return (str(row.id), title, age(row.updated, now), str(row.comments), reviewers(row), ci_mark(row.build))


# While a search text is set, folds are ignored so that every match shows.
def layout(rows: Iterable[InboxRow], filters: InboxFilters, folded: AbstractSet[str], now: datetime) -> list[Entry]:
    shown = apply_filters(rows, filters)
    entries: list[Entry] = []
    for name in SECTIONS:
        members = [row for row in shown if section(row) == name]
        hidden = name in folded and not filters.text
        title = Text(header(name, len(members), folded=hidden), style="bold")
        entries.append((HEADER + name, ("", title, "", "", "", "")))
        if not hidden:
            entries.extend((row_key(row), cells(row, now)) for row in members)
    return entries


def jump(keys: Sequence[str], current: int, direction: int) -> int | None:
    rows = [index for index, key in enumerate(keys) if not key.startswith(HEADER)]
    order = rows if direction > 0 else rows[::-1]
    return next((index for index in order if (index - current) * direction > 0), order[0] if order else None)


def position(keys: Sequence[str], current: int) -> tuple[int, int]:
    rows = [key for key in keys if not key.startswith(HEADER)]
    key = keys[current] if 0 <= current < len(keys) else HEADER
    return (rows.index(key) + 1 if key in rows else 0), len(rows)


def filter_line(filters: InboxFilters) -> Text:
    line = Text(_("filters"), style="dim")
    for name, label in FILTER_LABELS.items():
        line.append("  ").append(label, style="bold" if getattr(filters, name) else "dim")
    return line.append("  (Space f)", style="dim")


__all__ = [
    "COLUMNS",
    "FILTER_KEYS",
    "FILTER_LABELS",
    "FOLDED",
    "HEADER",
    "HINTS",
    "PREFIXES",
    "TITLES",
    "Entry",
    "age",
    "cells",
    "ci_mark",
    "filter_line",
    "header",
    "initials",
    "jump",
    "layout",
    "position",
    "reviewers",
    "row_key",
]

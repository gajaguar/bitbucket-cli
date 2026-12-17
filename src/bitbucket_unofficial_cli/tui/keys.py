from __future__ import annotations

from typing import TYPE_CHECKING
from typing import Any
from typing import ClassVar
from typing import NamedTuple
from typing import override

from rich.columns import Columns
from rich.text import Text
from textual.binding import Binding
from textual.screen import ModalScreen
from textual.widgets import DataTable
from textual.widgets import Static

from bitbucket_unofficial_cli.tui.i18n import _
from bitbucket_unofficial_cli.tui.preview import FULLSCREEN

if TYPE_CHECKING:
    from textual.app import ComposeResult
    from textual.dom import DOMNode
    from textual.screen import Screen


class Entry(NamedTuple):
    group: str
    key: str
    display: str
    description: str
    enabled: bool = True


def _actions(node: DOMNode) -> set[str]:
    package = __name__.split(".", maxsplit=1)[0]
    return {
        binding.action
        for cls in type(node).__mro__
        if cls.__module__.startswith(package)
        for binding in vars(cls).get("BINDINGS", [])
    }


def _sequences(*, full: bool, everything: bool) -> list[Entry]:
    group = _("sequence")
    if everything:
        return [
            Entry(group, "", "Space f m/b/t/d", _("Toggle a filter"), enabled=not full),
            Entry(group, "", "z a", _("Fold the section"), enabled=not full),
            Entry(group, "", "Space Space", _("Command palette")),
        ]
    filters = [] if full else [Entry(group, "f", "f", _("Filters"))]
    return [*filters, Entry(group, "space", "Space", _("Command palette"))]


# Read from active_bindings, so a key shows only when check_action lets it run, dimmed when it would refuse.
def entries(screen: Screen[Any], *, everything: bool = False) -> list[Entry]:
    app = screen.app
    rows: list[Entry] = []
    for key, (node, binding, enabled, _tooltip) in screen.active_bindings.items():
        on_app = node is app
        # Escape closes the menu, so it would never reach the binding it names.
        hidden = (on_app and not binding.show) or key == "escape"
        display = app.get_key_display(binding)
        # Keys that share one binding and key_display, such as Ctrl+I/Ctrl+N, are one entry.
        listed = (display, binding.description) in {(row.display, row.description) for row in rows}
        if binding.action in _actions(node) and (everything or not hidden) and not listed:
            group = _("global") if on_app else _("panel")
            rows.append(Entry(group, key, display, binding.description, enabled=enabled))
    if screen is not app.screen_stack[0]:
        return rows
    return rows + _sequences(full=screen.has_class(FULLSCREEN), everything=everything)


class WhichKey(Static):
    DEFAULT_CSS = "WhichKey { height: auto; display: none; padding: 0 1; background: $panel; }"

    def show(self, rows: list[Entry]) -> None:
        items = [
            Text.assemble((row.display, "bold"), " ", row.description, style="" if row.enabled else "dim")
            for row in rows
        ]
        self.update(Columns(items, padding=(0, 3)))


class HelpScreen(ModalScreen[None]):
    DEFAULT_CSS = """
    HelpScreen { align: center middle; }
    HelpScreen > DataTable { width: auto; max-width: 90%; height: auto; max-height: 80%; border: round $success; }
    """
    BINDINGS: ClassVar = [Binding("escape,question_mark,q", "dismiss", _("Close"))]

    def __init__(self, rows: list[Entry]) -> None:
        super().__init__()
        self.rows = rows

    @override
    def compose(self) -> ComposeResult:
        table: DataTable[Text] = DataTable(cursor_type="none", zebra_stripes=True)
        table.border_title = _("Keys")
        yield table

    def on_mount(self) -> None:
        table = self.query_one(DataTable)
        table.add_columns(_("Group"), _("Key"), _("Action"))
        for row in self.rows:
            style = "" if row.enabled else "dim"
            table.add_row(*(Text(cell, style=style) for cell in (row.group, row.display, row.description)))


__all__ = ["Entry", "HelpScreen", "WhichKey", "entries"]

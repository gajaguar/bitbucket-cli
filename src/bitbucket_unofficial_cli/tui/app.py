from __future__ import annotations

from dataclasses import fields
from dataclasses import replace
from datetime import UTC
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING
from typing import Any
from typing import ClassVar
from typing import Final
from typing import NamedTuple
from typing import override

from bitbucket.errors import BitbucketError
from bitbucket.errors import RateLimitError
from rich.text import Text
from textual import events
from textual import on
from textual import work
from textual.actions import SkipAction
from textual.app import App
from textual.app import SystemCommand
from textual.binding import Binding
from textual.containers import Horizontal
from textual.containers import Vertical
from textual.widgets import DataTable
from textual.widgets import Footer
from textual.widgets import Header
from textual.widgets import OptionList
from textual.widgets import Static

from bitbucket_unofficial_cli.runtime.errors import CliError
from bitbucket_unofficial_cli.runtime.errors import describe
from bitbucket_unofficial_cli.services.inbox import InboxFilters
from bitbucket_unofficial_cli.services.inbox import apply_filters
from bitbucket_unofficial_cli.services.inbox import matches
from bitbucket_unofficial_cli.services.inbox import section
from bitbucket_unofficial_cli.tui.i18n import _
from bitbucket_unofficial_cli.tui.keys import HelpScreen
from bitbucket_unofficial_cli.tui.keys import WhichKey
from bitbucket_unofficial_cli.tui.keys import entries
from bitbucket_unofficial_cli.tui.palette import PullRequests
from bitbucket_unofficial_cli.tui.palette import Repositories
from bitbucket_unofficial_cli.tui.pipelines import RepositoriesScreen
from bitbucket_unofficial_cli.tui.preview import FULLSCREEN
from bitbucket_unofficial_cli.tui.preview import PreviewPanel
from bitbucket_unofficial_cli.tui.preview import ReviewArea
from bitbucket_unofficial_cli.tui.sections import COLUMNS
from bitbucket_unofficial_cli.tui.sections import FILTER_KEYS
from bitbucket_unofficial_cli.tui.sections import FILTER_LABELS
from bitbucket_unofficial_cli.tui.sections import FOLDED
from bitbucket_unofficial_cli.tui.sections import HEADER
from bitbucket_unofficial_cli.tui.sections import HINTS
from bitbucket_unofficial_cli.tui.sections import PREFIXES
from bitbucket_unofficial_cli.tui.sections import filter_line
from bitbucket_unofficial_cli.tui.sections import jump
from bitbucket_unofficial_cli.tui.sections import layout
from bitbucket_unofficial_cli.tui.sections import position
from bitbucket_unofficial_cli.tui.sections import row_key

if TYPE_CHECKING:
    from collections.abc import Callable
    from collections.abc import Iterable

    from bitbucket.workspace import WorkspaceClient
    from textual.app import ComposeResult
    from textual.screen import Screen
    from textual.widget import Widget

    from bitbucket_unofficial_cli.config.settings import TuiSettings
    from bitbucket_unofficial_cli.services.inbox import InboxRow

type InboxLoader = Callable[[Callable[[str], None]], list[InboxRow]]  # pylint: disable=gajaguar-module-const-naming
type AccountLoader = Callable[[], str]  # pylint: disable=gajaguar-module-const-naming

# A cap, so a long Retry-After cannot leave the inbox stale for hours.
MAX_RATE_LIMIT_WAIT: Final = 300.0
INBOX_PANEL: Final = 2
PREVIEW_PANEL: Final = 3
# PreviewPanel.focus passes the focus to its active tab.
PANELS: Final = (("#nav", _("NAV")), ("#inbox", _("LIST")), ("#panel-3", _("PREVIEW")), ("#repos", _("REPOS")))
# Full screen hides the list, so these would act on rows the user cannot see.
HIDDEN_LIST_ACTIONS: Final = frozenset({"search", "match", "focus_panel", "cycle_panel"})
HISTORY_SIZE: Final = 50
GONE: Final = _("#{id} is no longer in the list.")


class View(NamedTuple):
    panel: int
    tab: str
    fullscreen: bool
    key: str | None


def _panel_of(focused: Widget | None) -> int:
    panels = [node for node in focused.ancestors_with_self if node.has_class("panel")] if focused else []
    return int(str(panels[0].id).removeprefix("panel-")) if panels else 0


def _status(segments: list[str]) -> str:
    return " │ ".join(segment for segment in segments if segment)


class InboxTable(DataTable[str]):
    # Enter falls through to ReviewArea's full screen, which pins the row now; RowSelected would land after later keys.
    @override
    def action_select_cursor(self) -> None:
        raise SkipAction


class InboxApp(App[None]):
    TITLE = _("Bitbucket inbox")
    CSS = """
    #left { width: 28; }
    #panel-1 { height: auto; }
    #panel-3 { height: 40%; }
    #tabs { height: 1fr; }
    .-fullscreen #left, .-fullscreen #panel-2 { display: none; }
    .-fullscreen #panel-3 { height: 1fr; }
    .panel { border: round $panel-lighten-2; border-title-color: $text-muted; }
    .panel:focus-within { border: round $success; border-title-color: $success; }
    .panel OptionList, .panel OptionList:focus { border: none; }
    #filters { height: 1; padding: 0 1; }
    #statusline { height: 1; background: $panel; }
    #status-panel { width: auto; padding: 0 1; background: $success; color: $background; text-style: bold; }
    #status { width: 1fr; padding: 0 1; }
    #status-workspace { width: auto; padding: 0 1; background: $panel-lighten-2; }
    """
    BINDINGS: ClassVar = [
        Binding("j", "cursor(1)", _("Down"), show=False),
        Binding("k", "cursor(-1)", _("Up"), show=False),
        Binding("slash", "search", _("Search")),
        Binding("n", "match(1)", _("Next match"), show=False),
        Binding("N", "match(-1)", _("Previous match"), show=False),
        Binding("question_mark", "help", _("Keys")),
        Binding("colon", "command_palette", _("Command palette"), show=False),
        # Textual adds its own ctrl+p only when no binding runs command_palette.
        Binding("ctrl+p", "command_palette", _("Command palette"), show=False, priority=True),
        Binding("ctrl+o", "history(-1)", _("Previous view"), show=False),
        # Terminals send Ctrl+I as Tab unless they speak the kitty keyboard protocol, so Ctrl+N goes forward too.
        Binding("ctrl+i,ctrl+n", "history(1)", _("Next view"), show=False, key_display="^i/^n"),
        Binding("r", "refresh", _("Refresh")),
        Binding("p", "pipelines", _("Run pipeline")),
        Binding("q", "quit", _("Quit")),
        *(Binding(str(number), f"focus_panel({number})", _("Focus panel"), show=False) for number in range(1, 5)),
        Binding("l", "cycle_panel(1)", _("Next panel"), show=False),
        Binding("h", "cycle_panel(-1)", _("Previous panel"), show=False),
        # Priority, or the screen's focus_next takes Tab first; check_action lets it through on pushed screens.
        Binding("tab", "cycle_panel(1)", _("Next panel"), show=False, priority=True),
        Binding("shift+tab", "cycle_panel(-1)", _("Previous panel"), show=False, priority=True),
    ]
    COMMANDS: ClassVar = App.COMMANDS | {PullRequests, Repositories}

    def __init__(
        self,
        loader: InboxLoader,
        settings: TuiSettings,
        workspace: WorkspaceClient,
        account: AccountLoader,
    ) -> None:
        super().__init__()
        self.loader = loader
        self.account = account
        self.settings = settings
        self.workspace = workspace
        self.rows: list[InboxRow] = []
        self.filters = InboxFilters()
        self.folded = set(FOLDED)
        self.keys: list[str] = []
        self.prefix = ""
        self.typing = False
        self.origin: str | None = None
        self.history: list[View] = []
        self.at = 0
        self.seen: View | None = None
        self.settling = False

    @override
    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal():
            with Vertical(id="left"):
                with Vertical(classes="panel", id="panel-1") as navigation:
                    navigation.border_title = Text(_("[1] Navigation"))
                    yield OptionList(_("For you"), id="nav")
                with Vertical(classes="panel", id="panel-4") as repositories:
                    repositories.border_title = Text(_("[4] Recent repos"))
                    yield OptionList(id="repos")
            with ReviewArea(self.load, self._show_preview):
                with Vertical(classes="panel", id="panel-2") as inbox:
                    inbox.border_title = Text(_("[2] Pull requests · For you"))
                    yield Static(filter_line(self.filters), id="filters")
                    yield InboxTable(id="inbox", cursor_type="row", zebra_stripes=True)
                yield PreviewPanel(self.workspace, self.account)
        yield WhichKey(id="whichkey")
        with Horizontal(id="statusline"):
            yield Static(id="status-panel")
            yield Static(id="status", markup=False)
            yield Static(str(self.workspace.slug), id="status-workspace", markup=False)
        yield Footer()

    def on_mount(self) -> None:
        self.theme = "gruvbox"
        inbox = self.query_one("#inbox", DataTable)
        inbox.add_columns(*(_(column) for column in COLUMNS))
        inbox.focus()
        self.load()
        if self.settings.refresh_interval:
            self.set_interval(self.settings.refresh_interval, self.load)

    @override
    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        del parameters
        # The inbox keys act on the inbox only; a pushed screen's Tab and Esc run as app actions, so those pass.
        if len(self.screen_stack) > 1 and action not in {"quit", "help", "focus_next", "focus_previous", "pop_screen"}:
            return False
        if action in HIDDEN_LIST_ACTIONS and self.screen_stack[0].has_class(FULLSCREEN):
            return False
        if action == "history" and self.typing:
            return False
        return action != "refresh" or self.settings.refresh_key

    # Before the bindings, so that a search types every key and a pending prefix swallows the next one.
    @override
    async def on_event(self, event: events.Event) -> None:
        if isinstance(event, events.Key) and not event.is_forwarded and len(self.screen_stack) == 1:
            # The user acts again, so a restore that never settled stops holding the history back.
            self.settling = False
            pending = self.prefix
            if self._captured(event):
                self._show_status()
                return
            if pending:
                self._show_status()
        elif isinstance(event, events.MouseDown) and self.prefix:
            self.prefix = ""
            self._show_status()
        await super().on_event(event)

    def action_cursor(self, step: int) -> None:
        base = self.screen_stack[0]
        focused = base.focused
        in_preview = focused is not None and _panel_of(focused) == PREVIEW_PANEL
        target = focused if focused is not None and in_preview else base.query_one("#inbox", DataTable)
        if isinstance(target, DataTable):
            (target.action_cursor_down if step > 0 else target.action_cursor_up)()
        else:
            (target.scroll_down if step > 0 else target.scroll_up)()

    def action_search(self) -> None:
        self.query_one("#inbox", DataTable).focus()
        self.origin = self._cursor_key()
        self.typing = True
        self._search("")

    def action_match(self, direction: int) -> None:
        table = self.query_one("#inbox", DataTable)
        index = jump(self.keys, table.cursor_row, direction) if self.filters.text else None
        if index is not None:
            table.move_cursor(row=index)

    def action_help(self) -> None:
        self.push_screen(HelpScreen(entries(self.screen, everything=True)))

    def action_history(self, step: int) -> None:
        index = self.at + step
        if 0 <= index < len(self.history):
            self.at = index
            self._restore(self.history[index])

    def action_refresh(self) -> None:
        self.load()

    @override
    def get_system_commands(self, screen: Screen[Any]) -> Iterable[SystemCommand]:
        # Textual's Keys is its own help panel, and Maximize would pin a widget over the layout.
        yield from (c for c in super().get_system_commands(screen) if c.title not in {"Keys", "Maximize", "Minimize"})
        yield SystemCommand(_("Keys"), _("Show every key and what it does"), self.action_help)
        yield SystemCommand(_("Run pipeline"), _("Pick a repository and run a pipeline"), self.action_pipelines)
        if self.settings.refresh_key:
            yield SystemCommand(_("Refresh"), _("Load the pull requests again"), self.load)
        # `/` and `Space f` are off in full screen, where the list is hidden.
        if not self.screen_stack[0].has_class(FULLSCREEN):
            for name, label in FILTER_LABELS.items():
                yield SystemCommand(
                    _("Filter: {name}").format(name=label),
                    _("Toggle the {name} filter").format(name=label),
                    partial(self._toggle_filter, name),
                )

    def action_pipelines(self) -> None:
        self.push_screen(RepositoriesScreen(self.workspace))

    def action_focus_panel(self, number: int) -> None:
        target = self.query_one(PANELS[number - 1][0])
        # An immediate focus, unlike .focus(): a key queued behind this one must see it.
        if isinstance(target, PreviewPanel):
            target.take_focus()
        else:
            self.screen.set_focus(target)

    def action_cycle_panel(self, step: int) -> None:
        self.action_focus_panel((_panel_of(self.screen_stack[0].focused) - 1 + step) % len(PANELS) + 1)

    def on_descendant_focus(self) -> None:
        # A click can move the focus mid-search; the mode ends and the text stays, as with Enter.
        if self.typing and _panel_of(self.screen_stack[0].focused) != INBOX_PANEL:
            self.typing = False
        self._show_status()

    @on(DataTable.RowSelected, "#inbox")
    def _expand(self, event: DataTable.RowSelected) -> None:
        key = str(event.row_key.value)
        # A click's selection lands after the keys queued behind it: only the row still under the cursor is expanded.
        if not key.startswith(HEADER) and key == self._cursor_key():
            self._show_preview()
            self.screen_stack[0].query_one(PreviewPanel).enter_fullscreen()

    @on(PreviewPanel.ViewChanged)
    def _view_changed(self) -> None:
        self._show_status()

    def _captured(self, event: events.Key) -> bool:
        if self.typing and not event.key.startswith("ctrl+"):
            self._type(event)
            return True
        if self.typing:
            return False
        pending, self.prefix = self.prefix, ""
        if pending == "space":
            return self._menu_key(event.key)
        # Esc restores the layout first; `z` and `Space f` swallow their next key, which would act on the hidden list.
        if self.screen_stack[0].has_class(FULLSCREEN) and (pending or event.key not in {"space", "z"}):
            return bool(pending)
        sequence = f"{pending} {event.key}".strip()
        if sequence in PREFIXES:
            self.prefix = sequence
        elif pending == "space f" and event.key in FILTER_KEYS:
            self._toggle_filter(FILTER_KEYS[event.key])
        elif sequence == "z a":
            self._fold()
        # Here, not in its binding, so that the keys queued behind `/` type too.
        elif sequence == "slash":
            self.action_search()
        elif event.key == "escape" and self.filters.text:
            self._search("")
        else:
            return bool(pending)
        return True

    # A menu key is not captured, so the bindings run it with the same checks as without the menu.
    def _menu_key(self, key: str) -> bool:
        base = self.screen_stack[0]
        listed = {entry.key for entry in entries(base)}
        if key == "space":
            self.action_command_palette()
        elif key == "f":
            self.prefix = "space f"
        elif key == "slash" and key in listed:
            self.action_search()
        elif key in listed:
            return False
        return True

    def _type(self, event: events.Key) -> None:
        text = self.filters.text
        if event.key in {"enter", "escape"}:
            self._search(text if event.key == "enter" else "", self.origin)
            self.typing = False
            self._remember(jump=event.key == "enter")
        elif event.key == "backspace":
            self._search(text[:-1])
        elif event.is_printable and event.character:
            self._search(text + event.character)

    def _search(self, text: str, target: str | None = None) -> None:
        self.filters = replace(self.filters, text=text)
        self.show_rows(target)

    def _toggle_filter(self, name: str) -> None:
        changes: dict[str, Any] = {name: not getattr(self.filters, name)}
        self.filters = replace(self.filters, **changes)
        self._refill()

    def _fold(self) -> None:
        key = self._cursor_key()
        if key is None:
            return
        row = next((row for row in self.rows if row_key(row) == key), None)
        name = section(row) if row else key.removeprefix(HEADER)
        self.folded ^= {name}
        self.show_rows(HEADER + name)

    def _cursor_key(self) -> str | None:
        cursor = self.screen_stack[0].query_one("#inbox", DataTable).cursor_row
        return self.keys[cursor] if 0 <= cursor < len(self.keys) else None

    # The selector keeps out the tables of pushed screens, which do not all stop this message.
    @on(DataTable.RowHighlighted, "#inbox")
    def _show_preview(self) -> None:
        base = self.screen_stack[0]
        # Full screen pins the pull request, so that a refresh cannot change the target of a key.
        if not base.has_class(FULLSCREEN):
            key = self._cursor_key()
            base.query_one(PreviewPanel).show(next((row for row in self.rows if row_key(row) == key), None))
        self._show_status()

    # The palette leaves a pushed screen behind, so these two run as methods, not as actions.
    def jump(self, key: str) -> None:
        base = self.screen_stack[0]
        preview = base.query_one(PreviewPanel)
        self._to_list()
        preview.moved = False
        found = self._reveal(key)
        # The sync: the preview shows the row under the cursor before a key targets it.
        self._show_preview()
        if not found:
            preview.moved, preview.landed = True, self._cursor_key()
            self.notify(GONE.format(id=key.rpartition("#")[2]), severity="warning")
        self.settling = False
        if found:
            self._remember(jump=True)
        self._show_status()

    def filter_repository(self, slug: str) -> None:
        self._to_list()
        self._search(slug, self._cursor_key())
        self.settling = False
        self._remember(jump=True)
        self._show_status()

    # Settling holds the views the move passes through back, so that the jump is one history entry.
    def _to_list(self) -> None:
        base = self.screen_stack[0]
        self.settling, self.typing = True, False
        base.remove_class(FULLSCREEN)
        base.set_focus(base.query_one("#inbox", DataTable))
        self.refresh_bindings()

    def _view(self) -> View | None:
        base = self.screen_stack[0]
        if self.typing or len(self.screen_stack) > 1:
            return None
        full = base.has_class(FULLSCREEN)
        # Full screen shows only the preview, and the focus reaches it one callback after the class.
        panel = PREVIEW_PANEL if full else _panel_of(base.focused)
        preview = base.query_one(PreviewPanel)
        # The row a refresh landed on was not picked, so the views keep the pull request the user had picked.
        key = self.seen.key if preview.moved and self.seen else preview.key
        return View(panel, preview.tab, full, key) if panel else None

    # A motion inside a view only updates its entry, so that j/k are not entries but back returns to that row.
    def _remember(self, *, jump: bool = False) -> None:
        view = self._view()
        if view is None:
            return
        if view == self.seen:
            self.settling = False
            return
        # The focus and highlight messages of a restore arrive later; the views they pass through are not entries.
        if self.settling:
            return
        seen, self.seen = self.seen, view
        if jump or seen is None or view[:3] != seen[:3]:
            self.history = [*self.history[: self.at + 1], view][-HISTORY_SIZE:]
            self.at = len(self.history) - 1
        elif self.history[self.at][:3] == view[:3]:
            self.history[self.at] = view

    def _restore(self, view: View) -> None:
        base = self.screen_stack[0]
        preview = base.query_one(PreviewPanel)
        self.seen, self.settling = None, True
        base.remove_class(FULLSCREEN)
        gone = view.key is not None and not self._reveal(view.key)
        # The sync: the preview shows the row under the cursor before full screen pins it or a key targets it.
        self._show_preview()
        if view.key is not None:
            preview.moved, preview.landed = gone, self._cursor_key()
        if gone:
            self.notify(GONE.format(id=str(view.key).rpartition("#")[2]), severity="warning")
        panel = INBOX_PANEL if gone and view.fullscreen else view.panel
        if preview.tab != view.tab:
            preview.switch(view.tab)
        self.action_focus_panel(panel)
        if view.fullscreen and not gone:
            preview.enter_fullscreen()
        self.seen = View(panel, view.tab, base.has_class(FULLSCREEN), view.key if gone else preview.key)
        self.refresh_bindings()
        self._show_status()

    # Unfolds the section and drops a search text that hide the row; a row gone or hidden by a toggle stays out.
    def _reveal(self, key: str) -> bool:
        row = next((row for row in self.rows if row_key(row) == key), None)
        if row is None or not matches(row, replace(self.filters, text="")):
            return False
        if key not in self.keys:
            self.folded.discard(section(row))
            if not matches(row, self.filters):
                self.filters = replace(self.filters, text="")
            self.show_rows(key)
        if key in self.keys:
            self.screen_stack[0].query_one("#inbox", DataTable).move_cursor(row=self.keys.index(key))
        return key in self.keys

    def _show_status(self) -> None:
        self._remember()
        base = self.screen_stack[0]
        panel = _panel_of(base.focused)
        base.query_one("#status-panel", Static).update(PANELS[panel - 1][1] if panel else "")
        text = self.filters.text
        search = f"/{text}" if self.typing or text else ""
        if text:
            search += " {}/{}".format(*position(self.keys, base.query_one("#inbox", DataTable).cursor_row))
        mark = f"⟲ {self.at + 1}/{len(self.history)}" if len(self.history) > 1 else ""
        base.query_one("#status", Static).update(_status([_("For you"), mark, HINTS.get(self.prefix) or search]))
        menu = base.query_one(WhichKey)
        menu.display = self.prefix == "space"
        if menu.display:
            menu.show(entries(base))

    def show_rows(self, target: str | None = None) -> None:
        # The inbox screen, not the active one: a refresh can finish while a pull request is open.
        base = self.screen_stack[0]
        table = base.query_one("#inbox", DataTable)
        target = target or self._cursor_key()
        table.clear()
        entries = layout(self.rows, self.filters, self.folded, datetime.now(UTC))
        self.keys = [key for key, _cells in entries]
        for key, cells in entries:
            table.add_row(*cells, key=key)
        if target not in self.keys:
            target = next((key for key in self.keys if not key.startswith(HEADER)), None)
        if target is not None:
            table.move_cursor(row=self.keys.index(target))
        active = [
            _(field.name.replace("_", " "))
            for field in fields(self.filters)
            if getattr(self.filters, field.name) is True
        ]
        shown = len(apply_filters(self.rows, self.filters))
        counts = _("{shown} of {total}").format(shown=shown, total=len(self.rows))
        self.sub_title = " · ".join([str(self.workspace.slug), counts, *active])
        base.query_one("#filters", Static).update(filter_line(self.filters))
        self._show_preview()

    def _loaded(self, rows: list[InboxRow]) -> None:
        self.rows = rows
        base = self.screen_stack[0]
        repositories = base.query_one("#repos", OptionList)
        repositories.clear_options()
        repositories.add_options(dict.fromkeys(row.repository for row in rows))
        base.query_one(PreviewPanel).invalidate()
        recorded = self.seen, list(self.history), self.at
        if self._refill():
            self.seen, self.history, self.at = recorded

    # The shown row, or the cursor row whose highlight is still queued, can drop out; the cursor then lands elsewhere.
    def _refill(self) -> bool:
        preview = self.screen_stack[0].query_one(PreviewPanel)
        picked = {key for key in (preview.key, self._cursor_key()) if key and not key.startswith(HEADER)}
        self.show_rows()
        if picked <= set(self.keys):
            return False
        preview.moved, preview.landed = True, self._cursor_key()
        return True

    # The SDK client is synchronous, so every Bitbucket call runs in a worker thread.
    @work(thread=True, exclusive=True)
    def load(self) -> None:
        try:
            rows = self.loader(self.notify)
        except RateLimitError as error:
            wait = min(error.retry_after or MAX_RATE_LIMIT_WAIT, MAX_RATE_LIMIT_WAIT)
            message = _("Bitbucket rate limit reached; retrying in {wait:.0f} s.").format(wait=wait)
            self.notify(message, severity="warning", timeout=wait)
            self.call_from_thread(self.set_timer, wait, self.load)
        except CliError as error:
            self.notify(error.message, severity="error", timeout=30)
        except BitbucketError as error:
            self.notify(describe(error), severity="error", timeout=30)
        else:
            self.call_from_thread(self._loaded, rows)


__all__ = [
    "MAX_RATE_LIMIT_WAIT",
    "PANELS",
    "AccountLoader",
    "InboxApp",
    "InboxLoader",
]

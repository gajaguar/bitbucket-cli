from __future__ import annotations

from dataclasses import fields
from dataclasses import replace
from typing import TYPE_CHECKING
from typing import Any
from typing import ClassVar
from typing import Final
from typing import override

from bitbucket.errors import BitbucketError
from bitbucket.errors import RateLimitError
from rich.text import Text
from textual import on
from textual import work
from textual.app import App
from textual.binding import Binding
from textual.containers import Horizontal
from textual.containers import Vertical
from textual.containers import VerticalScroll
from textual.widgets import DataTable
from textual.widgets import Footer
from textual.widgets import Header
from textual.widgets import Input
from textual.widgets import OptionList
from textual.widgets import Static

from bitbucket_unofficial_cli.runtime.errors import CliError
from bitbucket_unofficial_cli.runtime.errors import describe
from bitbucket_unofficial_cli.services.inbox import InboxFilters
from bitbucket_unofficial_cli.services.inbox import apply_filters
from bitbucket_unofficial_cli.tui.detail import PullRequestScreen
from bitbucket_unofficial_cli.tui.i18n import _
from bitbucket_unofficial_cli.tui.pipelines import RepositoriesScreen

if TYPE_CHECKING:
    from collections.abc import Callable

    from bitbucket.workspace import WorkspaceClient
    from textual.app import ComposeResult
    from textual.widget import Widget

    from bitbucket_unofficial_cli.config.settings import TuiSettings
    from bitbucket_unofficial_cli.services.inbox import InboxRow

type InboxLoader = Callable[[Callable[[str], None]], list[InboxRow]]  # pylint: disable=gajaguar-module-const-naming
type AccountLoader = Callable[[], str]  # pylint: disable=gajaguar-module-const-naming

COLUMNS: Final = ("Repository", "ID", "Title", "Author", "Approvals", "Comments", "Tasks", "Build", "Draft")
# A cap, so a long Retry-After cannot leave the inbox stale for hours.
MAX_RATE_LIMIT_WAIT: Final = 300.0
PANELS: Final = (("#nav", _("NAV")), ("#inbox", _("LIST")), ("#preview-scroll", _("PREVIEW")), ("#repos", _("REPOS")))


def _cells(row: InboxRow) -> tuple[str, ...]:
    return (
        row.repository,
        str(row.id),
        row.title,
        row.author,
        str(row.approvals),
        str(row.comments),
        str(row.tasks),
        row.build,
        _("draft") if row.draft else "",
    )


def _key(row: InboxRow) -> str:
    return f"{row.repository}#{row.id}"


def _preview(row: InboxRow) -> str:
    return "\n".join([
        _("{title} #{id}").format(title=row.title, id=row.id),
        _("{source} -> {destination}").format(source=row.source, destination=row.destination),
        _("Author: {author}").format(author=row.author),
        _("Repository: {repository}").format(repository=row.repository),
        _("Reviewers: {reviewers}").format(reviewers=", ".join(row.reviewers) or _("none")),
    ])


def _panel_of(focused: Widget | None) -> int:
    panels = [node for node in focused.ancestors_with_self if node.has_class("panel")] if focused else []
    return int(str(panels[0].id).removeprefix("panel-")) if panels else 0


def _status(segments: list[str]) -> str:
    return " │ ".join(segment for segment in segments if segment)


class InboxApp(App[None]):
    TITLE = _("Bitbucket inbox")
    CSS = """
    #left { width: 28; }
    #panel-1 { height: auto; }
    #panel-3 { height: 40%; }
    .panel { border: round $panel-lighten-2; border-title-color: $text-muted; }
    .panel:focus-within { border: round $success; border-title-color: $success; }
    .panel OptionList, .panel OptionList:focus { border: none; }
    #statusline { height: 1; background: $panel; }
    #status-panel { width: auto; padding: 0 1; background: $success; color: $background; text-style: bold; }
    #status { width: 1fr; padding: 0 1; }
    #status-workspace { width: auto; padding: 0 1; background: $panel-lighten-2; }
    """
    BINDINGS: ClassVar = [
        Binding("j", "cursor_down", _("Down"), show=False),
        Binding("k", "cursor_up", _("Up"), show=False),
        Binding("slash", "filter", _("Filter")),
        Binding("question_mark", "show_help_panel", _("Keys")),
        Binding("r", "refresh", _("Refresh")),
        Binding("m", "toggle_filter('needs_my_review')", _("Needs my review")),
        Binding("b", "toggle_filter('successful_builds')", _("Builds passed")),
        Binding("t", "toggle_filter('tasks_resolved')", _("Tasks resolved")),
        Binding("d", "toggle_filter('exclude_drafts')", _("No drafts")),
        Binding("p", "pipelines", _("Run pipeline")),
        Binding("q", "quit", _("Quit")),
        *(Binding(str(number), f"focus_panel({number})", _("Focus panel"), show=False) for number in range(1, 5)),
        Binding("l", "cycle_panel(1)", _("Next panel"), show=False),
        Binding("h", "cycle_panel(-1)", _("Previous panel"), show=False),
        # Priority, or the screen's focus_next takes Tab first; check_action lets it through on pushed screens.
        Binding("tab", "cycle_panel(1)", _("Next panel"), show=False, priority=True),
        Binding("shift+tab", "cycle_panel(-1)", _("Previous panel"), show=False, priority=True),
    ]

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
            with Vertical():
                with Vertical(classes="panel", id="panel-2") as inbox:
                    inbox.border_title = Text(_("[2] Pull requests · For you"))
                    yield Input(placeholder=_("Filter by repository, title or author"))
                    yield DataTable(id="inbox", cursor_type="row", zebra_stripes=True)
                with Vertical(classes="panel", id="panel-3") as preview:
                    preview.border_title = Text(_("[3] Preview"))
                    with VerticalScroll(id="preview-scroll"):
                        yield Static(id="preview", markup=False)
        with Horizontal(id="statusline"):
            yield Static(id="status-panel")
            yield Static(id="status", markup=False)
            yield Static(str(self.workspace.slug), id="status-workspace", markup=False)
        yield Footer()

    def on_mount(self) -> None:
        self.theme = "gruvbox"
        self.query_one(DataTable).add_columns(*(_(column) for column in COLUMNS))
        self.query_one(DataTable).focus()
        self.load()
        if self.settings.refresh_interval:
            self.set_interval(self.settings.refresh_interval, self.load)

    @override
    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        del parameters
        # The inbox keys act on the inbox only; a pushed screen's Tab runs as app.focus_next, so that passes.
        if len(self.screen_stack) > 1 and action not in {"quit", "show_help_panel", "focus_next", "focus_previous"}:
            return False
        return action != "refresh" or self.settings.refresh_key

    def action_cursor_down(self) -> None:
        self.query_one(DataTable).action_cursor_down()

    def action_cursor_up(self) -> None:
        self.query_one(DataTable).action_cursor_up()

    def action_filter(self) -> None:
        self.query_one(Input).focus()

    def action_refresh(self) -> None:
        self.load()

    def action_toggle_filter(self, name: str) -> None:
        changes: dict[str, Any] = {name: not getattr(self.filters, name)}
        self.filters = replace(self.filters, **changes)
        self.show_rows()

    def action_pipelines(self) -> None:
        self.push_screen(RepositoriesScreen(self.workspace))

    def action_focus_panel(self, number: int) -> None:
        self.query_one(PANELS[number - 1][0]).focus()

    def action_cycle_panel(self, step: int) -> None:
        self.action_focus_panel((_panel_of(self.screen_stack[0].focused) - 1 + step) % len(PANELS) + 1)

    def on_descendant_focus(self) -> None:
        self._show_status()

    def on_input_changed(self, event: Input.Changed) -> None:
        self.filters = replace(self.filters, text=event.value)
        self.show_rows()
        self._show_status()

    def on_input_submitted(self) -> None:
        self.query_one(DataTable).focus()

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        # Inbox rows are keyed `workspace/slug#id`; the slug opens the repository.
        full_name, pr_id = str(event.row_key.value).rsplit("#", 1)
        repository = self.workspace.repository(full_name.rpartition("/")[2])
        self.push_screen(PullRequestScreen(repository, int(pr_id), self.account))

    # The selector keeps out the tables of pushed screens, which do not all stop this message.
    @on(DataTable.RowHighlighted, "#inbox")
    def _show_preview(self) -> None:
        base = self.screen_stack[0]
        table = base.query_one("#inbox", DataTable)
        row = None
        if table.row_count:
            key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
            row = next((row for row in self.rows if _key(row) == key), None)
        base.query_one("#preview", Static).update(_preview(row) if row else "")

    def _show_status(self) -> None:
        base = self.screen_stack[0]
        panel = _panel_of(base.focused)
        base.query_one("#status-panel", Static).update(PANELS[panel - 1][1] if panel else "")
        text = self.filters.text
        base.query_one("#status", Static).update(_status([_("For you"), f"/{text}" if text else ""]))

    def show_rows(self) -> None:
        # The inbox screen, not the active one: a refresh can finish while a pull request is open.
        table = self.screen_stack[0].query_one("#inbox", DataTable)
        table.clear()
        shown = apply_filters(self.rows, self.filters)
        for row in shown:
            table.add_row(*_cells(row), key=_key(row))
        active = [
            _(field.name.replace("_", " "))
            for field in fields(self.filters)
            if getattr(self.filters, field.name) is True
        ]
        counts = _("{shown} of {total}").format(shown=len(shown), total=len(self.rows))
        self.sub_title = " · ".join([str(self.workspace.slug), counts, *active])
        self._show_preview()

    def loaded(self, rows: list[InboxRow]) -> None:
        self.rows = rows
        repositories = self.screen_stack[0].query_one("#repos", OptionList)
        repositories.clear_options()
        repositories.add_options(dict.fromkeys(row.repository for row in rows))
        self.show_rows()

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
            self.call_from_thread(self.loaded, rows)


__all__ = [
    "COLUMNS",
    "MAX_RATE_LIMIT_WAIT",
    "PANELS",
    "AccountLoader",
    "InboxApp",
    "InboxLoader",
]

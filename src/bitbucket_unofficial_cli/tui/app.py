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
from textual import work
from textual.app import App
from textual.binding import Binding
from textual.widgets import DataTable
from textual.widgets import Footer
from textual.widgets import Header
from textual.widgets import Input

from bitbucket_unofficial_cli.runtime.errors import CliError
from bitbucket_unofficial_cli.runtime.errors import describe
from bitbucket_unofficial_cli.services.inbox import InboxFilters
from bitbucket_unofficial_cli.services.inbox import apply_filters
from bitbucket_unofficial_cli.tui.detail import PullRequestScreen
from bitbucket_unofficial_cli.tui.pipelines import RepositoriesScreen

if TYPE_CHECKING:
    from collections.abc import Callable

    from bitbucket.workspace import WorkspaceClient
    from textual.app import ComposeResult

    from bitbucket_unofficial_cli.config.settings import TuiSettings
    from bitbucket_unofficial_cli.services.inbox import InboxRow

type InboxLoader = Callable[[Callable[[str], None]], list[InboxRow]]  # pylint: disable=gajaguar-module-const-naming
type AccountLoader = Callable[[], str]  # pylint: disable=gajaguar-module-const-naming

COLUMNS: Final = ("Repository", "ID", "Title", "Author", "Approvals", "Comments", "Tasks", "Build", "Draft")
# A cap, so a long Retry-After cannot leave the inbox stale for hours.
MAX_RATE_LIMIT_WAIT: Final = 300.0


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
        "draft" if row.draft else "",
    )


class InboxApp(App[None]):
    TITLE = "Bitbucket inbox"
    BINDINGS: ClassVar = [
        Binding("j", "cursor_down", "Down", show=False),
        Binding("k", "cursor_up", "Up", show=False),
        Binding("slash", "filter", "Filter"),
        Binding("question_mark", "show_help_panel", "Keys"),
        Binding("r", "refresh", "Refresh"),
        Binding("m", "toggle_filter('needs_my_review')", "Needs my review"),
        Binding("b", "toggle_filter('successful_builds')", "Builds passed"),
        Binding("t", "toggle_filter('tasks_resolved')", "Tasks resolved"),
        Binding("d", "toggle_filter('exclude_drafts')", "No drafts"),
        Binding("p", "pipelines", "Run pipeline"),
        Binding("q", "quit", "Quit"),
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
        yield Input(placeholder="Filter by repository, title or author")
        yield DataTable(cursor_type="row", zebra_stripes=True)
        yield Footer()

    def on_mount(self) -> None:
        self.query_one(DataTable).add_columns(*COLUMNS)
        self.query_one(DataTable).focus()
        self.load()
        if self.settings.refresh_interval:
            self.set_interval(self.settings.refresh_interval, self.load)

    @override
    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        del parameters
        # The inbox keys act on the inbox only, not on a pull request screen pushed over it.
        if len(self.screen_stack) > 1 and action not in {"quit", "show_help_panel"}:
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

    def on_input_changed(self, event: Input.Changed) -> None:
        self.filters = replace(self.filters, text=event.value)
        self.show_rows()

    def on_input_submitted(self) -> None:
        self.query_one(DataTable).focus()

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        # Inbox rows are keyed `workspace/slug#id`; the slug opens the repository.
        full_name, _, pr_id = str(event.row_key.value).rpartition("#")
        repository = self.workspace.repository(full_name.rpartition("/")[2])
        self.push_screen(PullRequestScreen(repository, int(pr_id), self.account))

    def show_rows(self) -> None:
        # The inbox screen, not the active one: a refresh can finish while a pull request is open.
        table = self.screen_stack[0].query_one(DataTable)
        table.clear()
        shown = apply_filters(self.rows, self.filters)
        for row in shown:
            table.add_row(*_cells(row), key=f"{row.repository}#{row.id}")
        active = [
            field.name.replace("_", " ") for field in fields(self.filters) if getattr(self.filters, field.name) is True
        ]
        self.sub_title = " · ".join([str(self.workspace.slug), f"{len(shown)} of {len(self.rows)}", *active])

    def loaded(self, rows: list[InboxRow]) -> None:
        self.rows = rows
        self.show_rows()

    # The SDK client is synchronous, so every Bitbucket call runs in a worker thread.
    @work(thread=True, exclusive=True)
    def load(self) -> None:
        try:
            rows = self.loader(self.notify)
        except RateLimitError as error:
            wait = min(error.retry_after or MAX_RATE_LIMIT_WAIT, MAX_RATE_LIMIT_WAIT)
            self.notify(f"Bitbucket rate limit reached; retrying in {wait:.0f} s.", severity="warning", timeout=wait)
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
    "AccountLoader",
    "InboxApp",
    "InboxLoader",
]

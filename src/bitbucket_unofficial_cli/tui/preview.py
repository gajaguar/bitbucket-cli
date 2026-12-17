from __future__ import annotations

from typing import TYPE_CHECKING
from typing import Any
from typing import ClassVar
from typing import Final
from typing import Self
from typing import override

from bitbucket.errors import BitbucketError
from bitbucket.errors import RateLimitError
from rich.text import Text
from textual import on
from textual import work
from textual.binding import Binding
from textual.containers import Vertical
from textual.containers import VerticalScroll
from textual.message import Message
from textual.widgets import ContentSwitcher
from textual.widgets import DataTable
from textual.widgets import Static
from textual.worker import get_current_worker

from bitbucket_unofficial_cli.runtime.errors import CliError
from bitbucket_unofficial_cli.runtime.errors import describe
from bitbucket_unofficial_cli.services.inbox import section
from bitbucket_unofficial_cli.services.pr_review import load_detail
from bitbucket_unofficial_cli.services.pr_review import merge
from bitbucket_unofficial_cli.services.pr_review import pull_request_pipelines
from bitbucket_unofficial_cli.services.pr_review import review
from bitbucket_unofficial_cli.services.pr_threads import load_tasks
from bitbucket_unofficial_cli.services.pr_threads import load_threads
from bitbucket_unofficial_cli.tui.detail import MergeScreen
from bitbucket_unofficial_cli.tui.detail import detail_text
from bitbucket_unofficial_cli.tui.i18n import _
from bitbucket_unofficial_cli.tui.sections import REVIEW_MARKS
from bitbucket_unofficial_cli.tui.sections import ci_mark
from bitbucket_unofficial_cli.tui.sections import row_key
from bitbucket_unofficial_cli.tui.tabs import CiTable
from bitbucket_unofficial_cli.tui.tabs import TabTable
from bitbucket_unofficial_cli.tui.tabs import TasksTable
from bitbucket_unofficial_cli.tui.tabs import ThreadsTable

if TYPE_CHECKING:
    from collections.abc import Callable
    from collections.abc import Collection

    from bitbucket.repository import RepositoryClient
    from bitbucket.workspace import WorkspaceClient
    from textual.app import ComposeResult
    from textual.timer import Timer

    from bitbucket_unofficial_cli.services.inbox import InboxRow
    from bitbucket_unofficial_cli.services.pr_review import PullRequestDetail

type Token = tuple[str, str]  # pylint: disable=gajaguar-module-const-naming

# Read at call time, so that tests can patch it.
PREVIEW_DELAY: Final = 0.3
FULLSCREEN: Final = "-fullscreen"
TABS: Final = {"summary": _("Summary"), "threads": _("Threads"), "tasks": _("Tasks"), "ci": _("CI")}
NAMES: Final = tuple(TABS)
WITHDRAW: Final = "withdraw the approval"


def summary(row: InboxRow | None, detail: PullRequestDetail | None = None) -> Text:
    if row is None:
        return Text()
    states = row.reviewer_states + ("",) * len(row.reviewers)
    marked = [REVIEW_MARKS.get(state, "") + name for name, state in zip(row.reviewers, states, strict=False)]
    text = Text(
        "\n".join([
            _("{title} #{id}").format(title=row.title, id=row.id),
            _("{source} -> {destination}").format(source=row.source, destination=row.destination),
            _("Author: {author}").format(author=row.author),
            _("Repository: {repository}").format(repository=row.repository),
            _("Reviewers: {reviewers}").format(reviewers=", ".join(marked) or _("none")),
            _("CI: {mark} · Open tasks: {tasks} · Comments: {comments}").format(
                mark=ci_mark(row.build), tasks=row.tasks, comments=row.comments
            ),
        ])
    )
    if detail is not None:
        text.append("\n\n").append_text(Text.from_markup(detail_text(detail)))
    return text


def tab_title(row: InboxRow | None, active: str) -> Text:
    title = Text(f"[3] #{row.id} · " if row else "[3] ")
    for index, (name, label) in enumerate(TABS.items()):
        if index:
            title.append(" │ ", style="dim")
        title.append(label, style="bold" if name == active else "dim")
    return title.append("  [ ]", style="dim")


class PreviewPanel(Vertical):
    class ViewChanged(Message):
        pass

    def __init__(self, workspace: WorkspaceClient, account: Callable[[], str]) -> None:
        super().__init__(id="panel-3", classes="panel")
        self.workspace = workspace
        self.account = account
        self.row: InboxRow | None = None
        self.tab = "summary"
        self.cache: dict[Token, Any] = {}
        self.generation = 0
        self.me = ""
        self.moved = False
        self.landed: str | None = None
        self.timer: Timer | None = None

    @property
    def key(self) -> str | None:
        return row_key(self.row) if self.row else None

    @override
    def compose(self) -> ComposeResult:
        with ContentSwitcher(initial="summary", id="tabs"):
            with VerticalScroll(id="summary"):
                yield Static(id="preview", markup=False)
            yield ThreadsTable(id="threads")
            yield TasksTable(id="tasks")
            yield CiTable(id="ci")

    def on_mount(self) -> None:
        self.border_title = tab_title(None, self.tab)

    @override
    def focus(self, scroll_visible: bool = True) -> Self:
        self.query_one(f"#{self.tab}").focus(scroll_visible)
        return self

    # Immediate, unlike focus(): a key queued behind this one must see the new focus.
    def take_focus(self) -> None:
        self.screen.set_focus(self.query_one(f"#{self.tab}"))

    def show(self, row: InboxRow | None) -> None:
        self.row = row
        # The highlights a refresh queues land on the row it moved to; only another row is the user's move.
        if self.moved and self.key != self.landed:
            self.moved = False
        self.paint()
        self.schedule()
        self.refresh_bindings()

    def switch(self, tab: str) -> None:
        follow = self.has_focus_within
        self.tab = tab
        self.query_one(ContentSwitcher).current = tab
        self.paint()
        self.schedule()
        if follow:
            self.take_focus()
        self.post_message(self.ViewChanged())

    def enter_fullscreen(self) -> None:
        if self.row is None:
            return
        self.moved = False
        self.screen.add_class(FULLSCREEN)
        self.take_focus()
        self.refresh_bindings()
        self.post_message(self.ViewChanged())

    def target(self) -> InboxRow | None:
        if self.moved:
            self.notify(_("The list changed; move the cursor to pick a pull request."), severity="warning")
            return None
        return self.row if self.row and section(self.row) != "closed" else None

    def invalidate(self) -> None:
        self.cache.clear()
        self.generation += 1

    def repository(self, row: InboxRow) -> RepositoryClient:
        return self.workspace.repository(row.repository.rpartition("/")[2])

    def forget(self, key: str, tabs: Collection[str] = NAMES) -> None:
        self.generation += 1
        for tab in tabs:
            self.cache.pop((key, tab), None)
        if key == self.key and self.tab in tabs:
            self.fetch_active()

    def paint(self) -> None:
        row, key = self.row, self.key
        self.border_title = tab_title(row, self.tab)
        detail = self.cache.get((key, "summary")) if key else None
        self.query_one("#preview", Static).update(summary(row, detail))
        if row is None or key is None:
            for table in self.query(TabTable):
                table.unbind()
            return
        if self.tab == "summary":
            return
        table = self.query_one(f"#{self.tab}", TabTable)
        if isinstance(table, ThreadsTable):
            table.me = self.me
        table.bind_to(key, self.repository(row), row.id)
        if (key, self.tab) in self.cache:
            table.show_data(self.cache[key, self.tab])

    def schedule(self) -> None:
        if self.timer is not None:
            self.timer.stop()
            self.timer = None
        if self.row is None:
            return
        # Textual's timer divides by its delay, so a zero delay (as in tests) loads on the next idle instead.
        if PREVIEW_DELAY:
            self.timer = self.set_timer(PREVIEW_DELAY, self.fetch_active)
        else:
            self.call_later(self.fetch_active)

    def fetch_active(self) -> None:
        row = self.row
        if row is None:
            return
        token = (row_key(row), self.tab)
        if token not in self.cache:
            self.load(token, self.generation, self._call(self.tab, self.repository(row), row))

    # A running thread cannot be killed, so `loaded` checks the token instead of trusting the result.
    @work(thread=True, exclusive=True, group="preview")
    def load(self, token: Token, generation: int, call: Callable[[], object]) -> None:
        try:
            result = call()
        except RateLimitError as error:
            wait = _("Bitbucket rate limit reached; try again in {wait:.0f} s.").format(wait=error.retry_after or 0)
            self.notify(wait, severity="warning")
        except CliError as error:
            self.notify(error.message, severity="error", timeout=30)
        except BitbucketError as error:
            self.notify(describe(error), severity="error", timeout=30)
        else:
            # An older load of the same token passes the token check, so it is dropped here.
            if not get_current_worker().is_cancelled:
                self.app.call_from_thread(self.loaded, token, generation, result)

    def loaded(self, token: Token, generation: int, result: object) -> None:
        if generation != self.generation:
            self.schedule()
            return
        self.cache[token] = result
        if token == (self.key, self.tab):
            self.paint()
            self.post_message(self.ViewChanged())

    # The SDK client is synchronous, so every Bitbucket call runs in a worker thread.
    @work(thread=True, group="actions")
    def act(self, call: Callable[[], str], done: Callable[[str], None]) -> None:
        try:
            result = call()
        except CliError as error:
            self.notify(error.message, severity="error", timeout=30)
        except BitbucketError as error:
            self.notify(describe(error), severity="error", timeout=30)
        else:
            self.app.call_from_thread(done, result)

    @on(TabTable.Changed)
    def _changed(self, event: TabTable.Changed) -> None:
        event.stop()
        self.forget(event.row_key)

    def _call(self, tab: str, repository: RepositoryClient, row: InboxRow) -> Callable[[], object]:
        pr_id, source = row.id, row.source

        def threads() -> object:
            self.me = self.me or self.account()
            return load_threads(repository, pr_id)

        calls: dict[str, Callable[[], object]] = {
            "summary": lambda: load_detail(repository, pr_id),
            "threads": threads,
            "tasks": lambda: load_tasks(repository, pr_id),
            "ci": lambda: pull_request_pipelines(repository, source),
        }
        return calls[tab]


class ReviewArea(Vertical):
    # The tab tables sit lower in the focus chain, so their own keys win over these.
    BINDINGS: ClassVar = [
        Binding("a", "review('approve the pull request')", _("Approve")),
        Binding("u", f"review('{WITHDRAW}')", _("Withdraw approval"), show=False),
        Binding("c", "review('request changes')", _("Request changes")),
        Binding("x", "review('withdraw the change request')", _("Withdraw request"), show=False),
        Binding("m", "merge", _("Merge")),
        Binding("left_square_bracket", "tab(-1)", _("Previous tab"), show=False),
        Binding("right_square_bracket", "tab(1)", _("Next tab")),
        Binding("t", "tab('threads')", _("Threads"), show=False),
        Binding("T", "tab('tasks')", _("Tasks"), show=False),
        Binding("enter", "expand", _("Full screen"), show=False),
        Binding("escape", "restore", _("Back")),
    ]

    def __init__(self, reload: Callable[[], object], sync: Callable[[], None]) -> None:
        super().__init__()
        self.reload = reload
        # The cursor moves before its RowHighlighted is handled, so a key queued behind `j` would hit the old row.
        self.sync = sync

    @property
    def panel(self) -> PreviewPanel:
        return self.query_one(PreviewPanel)

    @override
    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        panels = self.query(PreviewPanel)
        if not panels:
            return True
        row = panels.first().row
        if action == "restore":
            return self.screen.has_class(FULLSCREEN)
        # A disabled `u` of the thread or task table must not fall through to withdrawing the approval.
        if (
            action == "review"
            and parameters == (WITHDRAW,)
            and isinstance(self.app.focused, ThreadsTable | TasksTable)
        ):
            return False
        if action in {"review", "merge"}:
            return None if row is None or section(row) == "closed" else True
        return True

    def action_review(self, action: str) -> None:
        self.sync()
        panel = self.panel
        row = panel.target()
        if row is None:
            return
        repository, pr_id, key = panel.repository(row), row.id, row_key(row)

        def call() -> str:
            review(repository, pr_id, action)
            return _("Done: {action}.").format(action=action)

        def done(message: str) -> None:
            self.notify(message)
            panel.forget(key, ("summary",))

        panel.act(call, done)

    def action_merge(self) -> None:
        self.sync()
        panel = self.panel
        row = panel.target()
        if row is None:
            return
        repository, pr_id = panel.repository(row), row.id

        def merged(message: str) -> None:
            self.notify(message)
            self.reload()

        def merge_with(choice: tuple[str, str] | None) -> None:
            if choice is None:
                return
            self.notify(_("Merging; waiting for Bitbucket to finish."))
            panel.act(lambda: merge(repository, pr_id, *choice), merged)

        prompt = _("#{id} {title}").format(id=pr_id, title=row.title)
        self.app.push_screen(MergeScreen(prompt=prompt), merge_with)

    def action_tab(self, target: int | str) -> None:
        panel = self.panel
        panel.switch(target if isinstance(target, str) else NAMES[(NAMES.index(panel.tab) + target) % len(NAMES)])

    def action_expand(self) -> None:
        self.sync()
        self.panel.enter_fullscreen()

    def action_restore(self) -> None:
        key = self.panel.key
        inbox = self.query_one("#inbox", DataTable)
        self.screen.remove_class(FULLSCREEN)
        if key is not None and key in inbox.rows:
            inbox.move_cursor(row=inbox.get_row_index(key))
        self.screen.set_focus(inbox)
        # The preview stayed pinned while full screen; this repaints it from the row under the cursor.
        if inbox.row_count:
            cell = inbox.coordinate_to_cell_key(inbox.cursor_coordinate)
            inbox.post_message(DataTable.RowHighlighted(inbox, inbox.cursor_row, cell.row_key))
        self.refresh_bindings()
        self.post_message(PreviewPanel.ViewChanged())


__all__ = ["FULLSCREEN", "NAMES", "PREVIEW_DELAY", "TABS", "PreviewPanel", "ReviewArea", "summary", "tab_title"]

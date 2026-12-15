from __future__ import annotations

from typing import TYPE_CHECKING
from typing import Any
from typing import ClassVar
from typing import override

from bitbucket.errors import BitbucketError
from rich.markup import escape
from textual import work
from textual.binding import Binding
from textual.screen import ModalScreen
from textual.screen import Screen
from textual.widgets import DataTable
from textual.widgets import Footer
from textual.widgets import Header
from textual.widgets import Input
from textual.widgets import Log
from textual.widgets import Select
from textual.widgets import Static

from bitbucket_unofficial_cli.runtime.errors import CliError
from bitbucket_unofficial_cli.runtime.errors import describe
from bitbucket_unofficial_cli.services.pr_review import MERGE_STRATEGIES
from bitbucket_unofficial_cli.services.pr_review import load_detail
from bitbucket_unofficial_cli.services.pr_review import merge
from bitbucket_unofficial_cli.services.pr_review import pipeline_cells
from bitbucket_unofficial_cli.services.pr_review import pipeline_steps
from bitbucket_unofficial_cli.services.pr_review import pull_request_pipelines
from bitbucket_unofficial_cli.services.pr_review import review
from bitbucket_unofficial_cli.services.pr_review import step_cells
from bitbucket_unofficial_cli.services.pr_review import step_log
from bitbucket_unofficial_cli.services.pr_threads import add_comment
from bitbucket_unofficial_cli.services.pr_threads import add_task
from bitbucket_unofficial_cli.services.pr_threads import comment_cells
from bitbucket_unofficial_cli.services.pr_threads import delete_comment
from bitbucket_unofficial_cli.services.pr_threads import delete_task
from bitbucket_unofficial_cli.services.pr_threads import edit_comment
from bitbucket_unofficial_cli.services.pr_threads import edit_task
from bitbucket_unofficial_cli.services.pr_threads import is_mine
from bitbucket_unofficial_cli.services.pr_threads import load_tasks
from bitbucket_unofficial_cli.services.pr_threads import load_threads
from bitbucket_unofficial_cli.services.pr_threads import reopen_thread
from bitbucket_unofficial_cli.services.pr_threads import resolve_thread
from bitbucket_unofficial_cli.services.pr_threads import set_task_state
from bitbucket_unofficial_cli.services.pr_threads import task_cells
from bitbucket_unofficial_cli.tui.i18n import _

if TYPE_CHECKING:
    from collections.abc import Callable

    from bitbucket.models.comment import PullRequestComment
    from bitbucket.models.task import Task
    from bitbucket.models.task import TaskState
    from bitbucket.repository import RepositoryClient
    from textual.app import ComposeResult

    from bitbucket_unofficial_cli.services.pr_review import PullRequestDetail
    from bitbucket_unofficial_cli.services.pr_threads import Thread


def detail_text(detail: PullRequestDetail) -> str:
    reviewers = "\n".join(f"  {name}: {state}" for name, state in detail.reviewers) or _("  none")
    checks = "\n".join(f"  {name}: {status}" for name, status in detail.checks) or _("  none")
    return (
        f"[b]{escape(detail.title)}[/b]  {detail.state}  {escape(detail.source)} → {escape(detail.destination)}\n\n"
        f"{escape(detail.description) or _('(no description)')}\n\n"
        f"[b]{_('Reviewers')}[/b]\n{escape(reviewers)}\n\n[b]{_('Merge checks')}[/b]\n{escape(checks)}"
    )


class BitbucketScreen(Screen[None]):
    BINDINGS: ClassVar = [
        Binding("j", "cursor_down", _("Down"), show=False),
        Binding("k", "cursor_up", _("Up"), show=False),
        Binding("escape", "app.pop_screen", _("Back")),
    ]

    def action_cursor_down(self) -> None:
        self.query_one(DataTable).action_cursor_down()

    def action_cursor_up(self) -> None:
        self.query_one(DataTable).action_cursor_up()

    # The SDK client is synchronous, so every Bitbucket call runs in a worker thread.
    @work(thread=True)
    def fetch(self, call: Callable[[], Any], done: Callable[[Any], None]) -> None:
        try:
            result = call()
        except CliError as error:
            self.notify(error.message, severity="error", timeout=30)
        except BitbucketError as error:
            self.notify(describe(error), severity="error", timeout=30)
        else:
            self.app.call_from_thread(done, result)


class MergeScreen(ModalScreen[tuple[str, str] | None]):
    BINDINGS: ClassVar = [Binding("escape", "cancel", _("Cancel"))]

    @override
    def compose(self) -> ComposeResult:
        yield Select([(name, name) for name in MERGE_STRATEGIES], value=MERGE_STRATEGIES[0], allow_blank=False)
        yield Input(placeholder=_("Merge commit message; Enter merges, empty keeps Bitbucket's"))

    def on_mount(self) -> None:
        self.query_one(Input).focus()

    # Stopped so the inbox's filter handlers under this modal never see the message being typed.
    @staticmethod
    def on_input_changed(event: Input.Changed) -> None:
        event.stop()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.dismiss((str(self.query_one(Select).value), event.value))

    def action_cancel(self) -> None:
        self.dismiss(None)


class PullRequestScreen(BitbucketScreen):
    BINDINGS: ClassVar = [
        Binding("a", "review('approve the pull request')", _("Approve")),
        Binding("u", "review('withdraw the approval')", _("Withdraw approval")),
        Binding("c", "review('request changes')", _("Request changes")),
        Binding("x", "review('withdraw the change request')", _("Withdraw request")),
        Binding("m", "merge", _("Merge")),
        Binding("t", "threads", _("Threads")),
        Binding("T", "tasks", _("Tasks")),
        Binding("r", "reload", _("Reload")),
    ]

    def __init__(self, repository: RepositoryClient, pr_id: int, account: Callable[[], str]) -> None:
        super().__init__()
        self.repository = repository
        self.pr_id = pr_id
        self.account = account

    @override
    def compose(self) -> ComposeResult:
        yield Header()
        yield Static(id="detail")
        yield DataTable(cursor_type="row")
        yield Footer()

    def on_mount(self) -> None:
        self.sub_title = _("Pull request {pr_id}").format(pr_id=self.pr_id)
        self.query_one(DataTable).add_columns(_("Build"), _("State"), _("Result"), _("Created"))
        self.query_one(DataTable).focus()
        self.action_reload()

    def action_reload(self) -> None:
        self.fetch(lambda: load_detail(self.repository, self.pr_id), self.show_detail)

    def show_detail(self, detail: PullRequestDetail) -> None:
        self.query_one("#detail", Static).update(detail_text(detail))
        self.fetch(lambda: pull_request_pipelines(self.repository, detail.source), self.show_pipelines)

    def show_pipelines(self, pipelines: list[Any]) -> None:
        table = self.query_one(DataTable)
        table.clear()
        for pipeline in pipelines:
            table.add_row(*pipeline_cells(pipeline), key=str(pipeline.uuid))

    def done(self, message: str) -> None:
        self.notify(message)
        self.action_reload()

    def action_review(self, action: str) -> None:
        def call() -> str:
            review(self.repository, self.pr_id, action)
            return _("Done: {action}.").format(action=action)

        self.fetch(call, self.done)

    def action_merge(self) -> None:
        def merge_with(choice: tuple[str, str] | None) -> None:
            if choice is None:
                return
            self.notify(_("Merging; waiting for Bitbucket to finish."))
            self.fetch(lambda: merge(self.repository, self.pr_id, *choice), self.done)

        self.app.push_screen(MergeScreen(), merge_with)

    def action_threads(self) -> None:
        self.app.push_screen(ThreadsScreen(self.repository, self.pr_id, self.account))

    def action_tasks(self) -> None:
        self.app.push_screen(TasksScreen(self.repository, self.pr_id))

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        event.stop()
        self.app.push_screen(StepsScreen(self.repository, str(event.row_key.value)))


class StepsScreen(BitbucketScreen):
    def __init__(self, repository: RepositoryClient, pipeline: str) -> None:
        super().__init__()
        self.repository = repository
        self.pipeline = pipeline

    @override
    def compose(self) -> ComposeResult:
        yield Header()
        yield DataTable(cursor_type="row")
        yield Footer()

    def on_mount(self) -> None:
        self.sub_title = _("Steps; Enter shows the log")
        self.query_one(DataTable).add_columns(_("Step"), _("State"), _("Result"))
        self.query_one(DataTable).focus()
        self.action_reload()

    def action_reload(self) -> None:
        self.fetch(lambda: pipeline_steps(self.repository, self.pipeline), self.show_steps)

    def show_steps(self, steps: list[Any]) -> None:
        table = self.query_one(DataTable)
        table.clear()
        for step in steps:
            table.add_row(*step_cells(step), key=str(step.uuid))

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        event.stop()
        self.app.push_screen(LogScreen(self.repository, self.pipeline, str(event.row_key.value)))


class LogScreen(BitbucketScreen):
    def __init__(self, repository: RepositoryClient, pipeline: str, step: str) -> None:
        super().__init__()
        self.repository = repository
        self.pipeline = pipeline
        self.step = step

    @override
    def compose(self) -> ComposeResult:
        yield Header()
        yield Log()
        yield Footer()

    @override
    def action_cursor_down(self) -> None:
        self.query_one(Log).scroll_down()

    @override
    def action_cursor_up(self) -> None:
        self.query_one(Log).scroll_up()

    def on_mount(self) -> None:
        self.sub_title = _("Step log")
        self.query_one(Log).focus()
        self.fetch(lambda: step_log(self.repository, self.pipeline, self.step), self.query_one(Log).write)


class TextScreen(ModalScreen[str | None]):
    BINDINGS: ClassVar = [Binding("escape", "cancel", _("Cancel"))]

    def __init__(self, placeholder: str, value: str = "") -> None:
        super().__init__()
        self.placeholder = placeholder
        self.value = value

    @override
    def compose(self) -> ComposeResult:
        yield Input(value=self.value, placeholder=self.placeholder)

    def on_mount(self) -> None:
        self.query_one(Input).focus()

    # Stopped so the inbox's filter handlers under this modal never see the text being typed.
    @staticmethod
    def on_input_changed(event: Input.Changed) -> None:
        event.stop()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.dismiss(event.value.strip() or None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class EditorScreen(BitbucketScreen):
    COLUMNS: ClassVar[tuple[str, ...]] = ()

    def __init__(self, repository: RepositoryClient, pr_id: int) -> None:
        super().__init__()
        self.repository = repository
        self.pr_id = pr_id

    @override
    def compose(self) -> ComposeResult:
        yield Header()
        yield DataTable(cursor_type="row")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one(DataTable).add_columns(*self.COLUMNS)
        self.query_one(DataTable).focus()
        self.action_reload()

    def action_reload(self) -> None:
        raise NotImplementedError

    def selected(self) -> str | None:
        table = self.query_one(DataTable)
        if not table.row_count:
            return None
        return table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        event.stop()
        self.refresh_bindings()

    def act(self, call: Callable[[], None], message: str) -> None:
        def done(result: None) -> None:
            del result
            self.notify(message)
            self.action_reload()

        self.fetch(call, done)

    def ask(self, placeholder: str, then: Callable[[str], None], value: str = "") -> None:
        def answered(text: str | None) -> None:
            if text:
                then(text)

        self.app.push_screen(TextScreen(placeholder, value), answered)

    def confirm_delete(self, then: Callable[[], None]) -> None:
        def answered(text: str) -> None:
            if text == "delete":
                then()

        self.ask(_("Type delete and press Enter to delete it"), answered)


class ThreadsScreen(EditorScreen):
    COLUMNS: ClassVar = ("", _("Author"), _("Where"), _("Comment"), _("State"))
    BINDINGS: ClassVar = [
        Binding("n", "new", _("New thread")),
        Binding("r", "reply", _("Reply")),
        Binding("s", "resolve", _("Resolve")),
        Binding("u", "reopen", _("Reopen")),
        Binding("e", "edit", _("Edit mine")),
        Binding("d", "delete", _("Delete mine")),
    ]

    def __init__(self, repository: RepositoryClient, pr_id: int, account: Callable[[], str]) -> None:
        super().__init__(repository, pr_id)
        self.account = account
        self.me = ""
        self.threads: list[Thread] = []
        self.thread_of: dict[str, Thread] = {}
        self.expanded: set[str] = set()

    @override
    def on_mount(self) -> None:
        self.sub_title = _("Threads of pull request {pr_id}; Enter expands").format(pr_id=self.pr_id)
        super().on_mount()

    @override
    def action_reload(self) -> None:
        def call() -> list[Thread]:
            self.me = self.me or self.account()
            return load_threads(self.repository, self.pr_id)

        self.fetch(call, self.show_threads)

    def show_threads(self, threads: list[Thread]) -> None:
        self.threads = threads
        self.thread_of = {str(c.id): t for t in threads for c in [t.root, *t.replies]}
        self.show_rows()

    def show_rows(self) -> None:
        table = self.query_one(DataTable)
        row = table.cursor_row
        table.clear()
        for thread in self.threads:
            key = str(thread.root.id)
            marker = f"{'▾' if key in self.expanded else '▸'} {len(thread.replies)}" if thread.replies else ""
            table.add_row(*comment_cells(thread.root, marker=marker), key=key)
            if key in self.expanded:
                for reply in thread.replies:
                    table.add_row(*comment_cells(reply, marker="  ↳"), key=str(reply.id))
        table.move_cursor(row=row)
        self.refresh_bindings()

    def current(self) -> PullRequestComment | None:
        key = self.selected()
        thread = self.thread_of.get(key or "")
        if thread is None:
            return None
        return next(c for c in [thread.root, *thread.replies] if str(c.id) == key)

    @override
    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        del parameters
        # Edit and delete are offered only on the user's own comments.
        if action in {"edit", "delete"}:
            comment = self.current()
            return comment is not None and is_mine(comment, self.me)
        return True

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        event.stop()
        key = str(event.row_key.value)
        thread = self.thread_of.get(key)
        # Only a thread with replies expands.
        if thread is None or not thread.replies or key != str(thread.root.id):
            return
        self.expanded ^= {key}
        self.show_rows()

    def action_new(self) -> None:
        self.ask(
            _("New thread; Enter posts it"),
            lambda text: self.act(lambda: add_comment(self.repository, self.pr_id, text), _("Thread added.")),
        )

    def action_reply(self) -> None:
        if (comment := self.current()) is None or comment.id is None:
            return
        parent = int(comment.id)
        self.ask(
            _("Reply; Enter posts it"),
            lambda text: self.act(lambda: add_comment(self.repository, self.pr_id, text, parent), _("Reply added.")),
        )

    def thread_root(self) -> int | None:
        thread = self.thread_of.get(self.selected() or "")
        return None if thread is None or thread.root.id is None else int(thread.root.id)

    def action_resolve(self) -> None:
        if (root := self.thread_root()) is not None:
            self.act(lambda: resolve_thread(self.repository, self.pr_id, root), _("Thread resolved."))

    def action_reopen(self) -> None:
        if (root := self.thread_root()) is not None:
            self.act(lambda: reopen_thread(self.repository, self.pr_id, root), _("Thread reopened."))

    def action_edit(self) -> None:
        if (comment := self.current()) is None or comment.id is None:
            return
        comment_id = int(comment.id)
        self.ask(
            _("Edit; Enter saves"),
            lambda text: self.act(lambda: edit_comment(self.repository, self.pr_id, comment_id, text), _("Saved.")),
            (comment.content.raw if comment.content else None) or "",
        )

    def action_delete(self) -> None:
        if (comment := self.current()) is None or comment.id is None:
            return
        comment_id = int(comment.id)
        self.confirm_delete(
            lambda: self.act(lambda: delete_comment(self.repository, self.pr_id, comment_id), _("Comment deleted."))
        )


class TasksScreen(EditorScreen):
    COLUMNS: ClassVar = (_("State"), _("Task"), _("Creator"))
    BINDINGS: ClassVar = [
        Binding("n", "new", _("New task")),
        Binding("e", "edit", _("Edit")),
        Binding("s", "state('RESOLVED')", _("Resolve")),
        Binding("u", "state('UNRESOLVED')", _("Reopen")),
        Binding("d", "delete", _("Delete")),
    ]

    def __init__(self, repository: RepositoryClient, pr_id: int) -> None:
        super().__init__(repository, pr_id)
        self.tasks: dict[str, Task] = {}

    @override
    def on_mount(self) -> None:
        self.sub_title = _("Tasks of pull request {pr_id}").format(pr_id=self.pr_id)
        super().on_mount()

    @override
    def action_reload(self) -> None:
        self.fetch(lambda: load_tasks(self.repository, self.pr_id), self.show_tasks)

    def show_tasks(self, tasks: list[Task]) -> None:
        self.tasks = {str(task.id): task for task in tasks}
        table = self.query_one(DataTable)
        row = table.cursor_row
        table.clear()
        for key, task in self.tasks.items():
            table.add_row(*task_cells(task), key=key)
        table.move_cursor(row=row)

    def selected_id(self) -> int | None:
        key = self.selected()
        return None if key is None else int(key)

    def action_new(self) -> None:
        self.ask(
            _("New task; Enter adds it"),
            lambda text: self.act(lambda: add_task(self.repository, self.pr_id, text), _("Task added.")),
        )

    def action_edit(self) -> None:
        if (task_id := self.selected_id()) is None:
            return
        task = self.tasks[str(task_id)]
        self.ask(
            _("Edit; Enter saves"),
            lambda text: self.act(lambda: edit_task(self.repository, self.pr_id, task_id, text), _("Saved.")),
            (task.content.raw if task.content else None) or "",
        )

    def action_state(self, state: TaskState) -> None:
        if (task_id := self.selected_id()) is not None:
            done = _("Task resolved.") if state == "RESOLVED" else _("Task reopened.")
            self.act(lambda: set_task_state(self.repository, self.pr_id, task_id, state), done)

    def action_delete(self) -> None:
        if (task_id := self.selected_id()) is not None:
            self.confirm_delete(
                lambda: self.act(lambda: delete_task(self.repository, self.pr_id, task_id), _("Task deleted."))
            )


__all__ = [
    "BitbucketScreen",
    "EditorScreen",
    "LogScreen",
    "MergeScreen",
    "PullRequestScreen",
    "StepsScreen",
    "TasksScreen",
    "TextScreen",
    "ThreadsScreen",
    "detail_text",
]

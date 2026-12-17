from __future__ import annotations

from typing import TYPE_CHECKING
from typing import Any
from typing import ClassVar
from typing import cast
from typing import override

from bitbucket.errors import BitbucketError
from textual import work
from textual.binding import Binding
from textual.message import Message
from textual.widgets import DataTable

from bitbucket_unofficial_cli.runtime.errors import CliError
from bitbucket_unofficial_cli.runtime.errors import describe
from bitbucket_unofficial_cli.services.pr_review import pipeline_cells
from bitbucket_unofficial_cli.services.pr_threads import add_comment
from bitbucket_unofficial_cli.services.pr_threads import add_task
from bitbucket_unofficial_cli.services.pr_threads import comment_cells
from bitbucket_unofficial_cli.services.pr_threads import delete_comment
from bitbucket_unofficial_cli.services.pr_threads import delete_task
from bitbucket_unofficial_cli.services.pr_threads import edit_comment
from bitbucket_unofficial_cli.services.pr_threads import edit_task
from bitbucket_unofficial_cli.services.pr_threads import is_mine
from bitbucket_unofficial_cli.services.pr_threads import reopen_thread
from bitbucket_unofficial_cli.services.pr_threads import resolve_thread
from bitbucket_unofficial_cli.services.pr_threads import set_task_state
from bitbucket_unofficial_cli.services.pr_threads import task_cells
from bitbucket_unofficial_cli.tui.detail import StepsScreen
from bitbucket_unofficial_cli.tui.detail import TextScreen
from bitbucket_unofficial_cli.tui.i18n import _

if TYPE_CHECKING:
    from collections.abc import Callable

    from bitbucket.models.comment import PullRequestComment
    from bitbucket.models.task import Task
    from bitbucket.models.task import TaskState
    from bitbucket.repository import RepositoryClient

    from bitbucket_unofficial_cli.services.pr_threads import Thread


class TabTable(DataTable[Any]):
    COLUMNS: ClassVar[tuple[str, ...]] = ()

    class Changed(Message):
        def __init__(self, row_key: str) -> None:
            super().__init__()
            self.row_key = row_key

    def __init__(self, **kwargs: object) -> None:
        kwargs["cursor_type"] = "row"
        super().__init__(**cast("Any", kwargs))
        self.row_key: str | None = None
        self.repository: RepositoryClient | None = None
        self.pr_id: int | None = None

    @override
    def on_mount(self) -> None:
        self.add_columns(*self.COLUMNS)

    def bind_to(self, row_key: str, repository: RepositoryClient, pr_id: int) -> None:
        if row_key != self.row_key:
            self.clear()
            self._reset()
        self.row_key = row_key
        self.repository = repository
        self.pr_id = pr_id

    # A header row has no pull request: the actions must not keep the one loaded before it.
    def unbind(self) -> None:
        self.clear()
        self._reset()
        self.row_key, self.repository, self.pr_id = None, None, None

    def _reset(self) -> None:
        pass

    def _action_context(self) -> tuple[str, RepositoryClient, int] | None:
        if self.row_key is None or self.repository is None or self.pr_id is None:
            return None
        return self.row_key, self.repository, self.pr_id

    def selected(self) -> str | None:
        if not self.row_count:
            return None
        return self.coordinate_to_cell_key(self.cursor_coordinate).row_key.value

    def show_data(self, data: list[Any]) -> None:
        raise NotImplementedError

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

    def act(self, call: Callable[[], None], message: str, row_key: str) -> None:
        def done(result: None) -> None:
            del result
            self.notify(message)
            self.post_message(self.Changed(row_key))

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

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        event.stop()
        self.refresh_bindings()

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        event.stop()
        self.refresh_bindings()


class ThreadsTable(TabTable):
    COLUMNS: ClassVar = ("", _("Author"), _("Where"), _("Comment"), _("State"))
    BINDINGS: ClassVar = [
        Binding("n", "new", _("New thread")),
        Binding("r", "reply", _("Reply")),
        Binding("s", "resolve", _("Resolve")),
        Binding("u", "reopen", _("Reopen")),
        Binding("e", "edit", _("Edit mine")),
        Binding("d", "delete", _("Delete mine")),
    ]

    me: str = ""

    def __init__(self, **kwargs: object) -> None:
        super().__init__(**cast("Any", kwargs))
        self.threads: list[Thread] = []
        self.thread_of: dict[str, Thread] = {}
        self.expanded: set[str] = set()

    @override
    def _reset(self) -> None:
        self.threads = []
        self.thread_of = {}
        self.expanded = set()

    @override
    def show_data(self, data: list[Any]) -> None:
        self.threads = data
        self.thread_of = {str(c.id): t for t in self.threads for c in [t.root, *t.replies]}
        self.show_rows()

    def show_rows(self) -> None:
        row = self.cursor_row
        self.clear()
        for thread in self.threads:
            key = str(thread.root.id)
            marker = f"{'▾' if key in self.expanded else '▸'} {len(thread.replies)}" if thread.replies else ""
            self.add_row(*comment_cells(thread.root, marker=marker), key=key)
            if key in self.expanded:
                for reply in thread.replies:
                    self.add_row(*comment_cells(reply, marker="  ↳"), key=str(reply.id))
        self.move_cursor(row=row)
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
        if action in {"edit", "delete"}:
            comment = self.current()
            return comment is not None and is_mine(comment, self.me)
        return True

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        event.stop()
        if self._action_context() is None:
            return
        key = str(event.row_key.value)
        thread = self.thread_of.get(key)
        if thread is None or not thread.replies or key != str(thread.root.id):
            return
        self.expanded ^= {key}
        self.show_rows()

    def action_new(self) -> None:
        if (context := self._action_context()) is None:
            return
        row_key, repository, pr_id = context
        self.ask(
            _("New thread; Enter posts it"),
            lambda text: self.act(lambda: add_comment(repository, pr_id, text), _("Thread added."), row_key),
        )

    def action_reply(self) -> None:
        if (context := self._action_context()) is None or (comment := self.current()) is None or comment.id is None:
            return
        row_key, repository, pr_id = context
        parent = int(comment.id)
        self.ask(
            _("Reply; Enter posts it"),
            lambda text: self.act(lambda: add_comment(repository, pr_id, text, parent), _("Reply added."), row_key),
        )

    def thread_root(self) -> int | None:
        thread = self.thread_of.get(self.selected() or "")
        return None if thread is None or thread.root.id is None else int(thread.root.id)

    def action_resolve(self) -> None:
        if (context := self._action_context()) is None or (root := self.thread_root()) is None:
            return
        row_key, repository, pr_id = context
        self.act(lambda: resolve_thread(repository, pr_id, root), _("Thread resolved."), row_key)

    def action_reopen(self) -> None:
        if (context := self._action_context()) is None or (root := self.thread_root()) is None:
            return
        row_key, repository, pr_id = context
        self.act(lambda: reopen_thread(repository, pr_id, root), _("Thread reopened."), row_key)

    def action_edit(self) -> None:
        if (context := self._action_context()) is None or (comment := self.current()) is None or comment.id is None:
            return
        row_key, repository, pr_id = context
        comment_id = int(comment.id)
        self.ask(
            _("Edit; Enter saves"),
            lambda text: self.act(lambda: edit_comment(repository, pr_id, comment_id, text), _("Saved."), row_key),
            (comment.content.raw if comment.content else None) or "",
        )

    def action_delete(self) -> None:
        if (context := self._action_context()) is None or (comment := self.current()) is None or comment.id is None:
            return
        row_key, repository, pr_id = context
        comment_id = int(comment.id)
        self.confirm_delete(
            lambda: self.act(lambda: delete_comment(repository, pr_id, comment_id), _("Comment deleted."), row_key)
        )


class TasksTable(TabTable):
    COLUMNS: ClassVar = (_("State"), _("Task"), _("Creator"))
    BINDINGS: ClassVar = [
        Binding("n", "new", _("New task")),
        Binding("e", "edit", _("Edit")),
        Binding("s", "state('RESOLVED')", _("Resolve")),
        Binding("u", "state('UNRESOLVED')", _("Reopen")),
        Binding("d", "delete", _("Delete")),
    ]

    def __init__(self, **kwargs: object) -> None:
        super().__init__(**cast("Any", kwargs))
        self.tasks: dict[str, Task] = {}

    @override
    def _reset(self) -> None:
        self.tasks = {}

    @override
    def show_data(self, data: list[Any]) -> None:
        self.tasks = {str(task.id): task for task in data}
        row = self.cursor_row
        self.clear()
        for key, task in self.tasks.items():
            self.add_row(*task_cells(task), key=key)
        self.move_cursor(row=row)
        self.refresh_bindings()

    def selected_id(self) -> int | None:
        key = self.selected()
        return None if key is None else int(key)

    def action_new(self) -> None:
        if (context := self._action_context()) is None:
            return
        row_key, repository, pr_id = context
        self.ask(
            _("New task; Enter adds it"),
            lambda text: self.act(lambda: add_task(repository, pr_id, text), _("Task added."), row_key),
        )

    def action_edit(self) -> None:
        if (context := self._action_context()) is None or (task_id := self.selected_id()) is None:
            return
        row_key, repository, pr_id = context
        task = self.tasks[str(task_id)]
        self.ask(
            _("Edit; Enter saves"),
            lambda text: self.act(lambda: edit_task(repository, pr_id, task_id, text), _("Saved."), row_key),
            (task.content.raw if task.content else None) or "",
        )

    def action_state(self, state: TaskState) -> None:
        if (context := self._action_context()) is None or (task_id := self.selected_id()) is None:
            return
        row_key, repository, pr_id = context
        done = _("Task resolved.") if state == "RESOLVED" else _("Task reopened.")
        self.act(lambda: set_task_state(repository, pr_id, task_id, state), done, row_key)

    def action_delete(self) -> None:
        if (context := self._action_context()) is None or (task_id := self.selected_id()) is None:
            return
        row_key, repository, pr_id = context
        self.confirm_delete(
            lambda: self.act(lambda: delete_task(repository, pr_id, task_id), _("Task deleted."), row_key)
        )


class CiTable(TabTable):
    COLUMNS: ClassVar = (_("Build"), _("State"), _("Result"), _("Created"))

    @override
    def show_data(self, data: list[Any]) -> None:
        row = self.cursor_row
        self.clear()
        for pipeline in data:
            self.add_row(*pipeline_cells(pipeline), key=str(pipeline.uuid))
        self.move_cursor(row=row)
        self.refresh_bindings()

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        event.stop()
        if (context := self._action_context()) is None:
            return
        _, repository, _ = context
        pipeline_uuid = str(event.row_key.value)
        self.app.push_screen(StepsScreen(repository, pipeline_uuid))


__all__ = ["CiTable", "TabTable", "TasksTable", "ThreadsTable"]

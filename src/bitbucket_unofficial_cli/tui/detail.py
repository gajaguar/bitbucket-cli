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
from bitbucket_unofficial_cli.services.pr_review import pipeline_steps
from bitbucket_unofficial_cli.services.pr_review import step_cells
from bitbucket_unofficial_cli.services.pr_review import step_log
from bitbucket_unofficial_cli.tui.i18n import _

if TYPE_CHECKING:
    from collections.abc import Callable

    from bitbucket.repository import RepositoryClient
    from textual.app import ComposeResult

    from bitbucket_unofficial_cli.services.pr_review import PullRequestDetail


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

    def __init__(self, prompt: str = "") -> None:
        super().__init__()
        self.prompt = prompt

    @override
    def compose(self) -> ComposeResult:
        if self.prompt:
            yield Static(self.prompt, markup=False)
        yield Select([(name, name) for name in MERGE_STRATEGIES], value=MERGE_STRATEGIES[0], allow_blank=False)
        yield Input(placeholder=_("Merge commit message; Enter merges, empty keeps Bitbucket's"))

    def on_mount(self) -> None:
        self.query_one(Input).focus()

    # Stopped so the inbox's filter handlers under this modal never see the message being typed.
    @staticmethod
    def on_input_changed(event: Input.Changed) -> None:
        event.stop()

    # Enter and Esc queued in one batch both close the prompt; the second must not pop the inbox.
    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        if self.is_active:
            self.dismiss((str(self.query_one(Select).value), event.value))

    def action_cancel(self) -> None:
        if self.is_active:
            self.dismiss(None)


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
        if self.is_active:
            self.dismiss(event.value.strip() or None)

    def action_cancel(self) -> None:
        if self.is_active:
            self.dismiss(None)


__all__ = ["BitbucketScreen", "LogScreen", "MergeScreen", "StepsScreen", "TextScreen", "detail_text"]

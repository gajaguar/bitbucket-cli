from __future__ import annotations

from typing import TYPE_CHECKING
from typing import ClassVar
from typing import override

from textual.binding import Binding
from textual.screen import ModalScreen
from textual.widgets import DataTable
from textual.widgets import Footer
from textual.widgets import Header
from textual.widgets import Input
from textual.widgets import Select
from textual.widgets import Static

from bitbucket_unofficial_cli.services.custom_pipelines import branch_names
from bitbucket_unofficial_cli.services.custom_pipelines import load_custom_pipelines
from bitbucket_unofficial_cli.services.custom_pipelines import run_custom_pipeline
from bitbucket_unofficial_cli.services.custom_pipelines import stop_pipeline
from bitbucket_unofficial_cli.services.pull_requests import repository_slugs
from bitbucket_unofficial_cli.services.scopes import needing
from bitbucket_unofficial_cli.tui.detail import BitbucketScreen
from bitbucket_unofficial_cli.tui.detail import StepsScreen
from bitbucket_unofficial_cli.tui.detail import TextScreen
from bitbucket_unofficial_cli.tui.i18n import _

if TYPE_CHECKING:
    from bitbucket.models.pipeline import Pipeline
    from bitbucket.repository import RepositoryClient
    from bitbucket.workspace import WorkspaceClient
    from textual.app import ComposeResult

    from bitbucket_unofficial_cli.services.custom_pipelines import CustomPipeline
    from bitbucket_unofficial_cli.services.custom_pipelines import Variable


class PickerScreen(BitbucketScreen):
    TITLE_TEXT: ClassVar = ""

    @override
    def compose(self) -> ComposeResult:
        yield Header()
        yield DataTable(cursor_type="row")
        yield Footer()

    def on_mount(self) -> None:
        self.sub_title = self.TITLE_TEXT
        self.query_one(DataTable).add_columns(_("Name"))
        self.query_one(DataTable).focus()
        self.fetch(self.load, self.show)

    def load(self) -> list[str]:
        raise NotImplementedError

    def chosen(self, name: str) -> None:
        raise NotImplementedError

    def show(self, names: list[str]) -> None:
        for name in names:
            self.query_one(DataTable).add_row(name, key=name)

    # Stopped so the inbox under this screen never opens a pull request.
    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        event.stop()
        self.chosen(str(event.row_key.value))


class RepositoriesScreen(PickerScreen):
    TITLE_TEXT: ClassVar = _("Run a custom pipeline: pick a repository")

    def __init__(self, workspace: WorkspaceClient) -> None:
        super().__init__()
        self.workspace = workspace

    @override
    def load(self) -> list[str]:
        with needing("list repositories"):
            return repository_slugs(self.workspace)

    @override
    def chosen(self, name: str) -> None:
        self.app.push_screen(BranchesScreen(self.workspace.repository(name)))


class BranchesScreen(PickerScreen):
    TITLE_TEXT: ClassVar = _("Run a custom pipeline: pick a branch")

    def __init__(self, repository: RepositoryClient) -> None:
        super().__init__()
        self.repository = repository

    @override
    def load(self) -> list[str]:
        return branch_names(self.repository)

    @override
    def chosen(self, name: str) -> None:
        self.app.push_screen(CustomPipelinesScreen(self.repository, name))


class CustomPipelinesScreen(PickerScreen):
    TITLE_TEXT: ClassVar = _("Run a custom pipeline: pick the pipeline")

    def __init__(self, repository: RepositoryClient, branch: str) -> None:
        super().__init__()
        self.repository = repository
        self.branch = branch
        self.pipelines: dict[str, CustomPipeline] = {}

    @override
    def load(self) -> list[str]:
        self.pipelines = {pipeline.name: pipeline for pipeline in load_custom_pipelines(self.repository, self.branch)}
        if not self.pipelines:
            self.notify(_("{branch} declares no custom pipeline.").format(branch=self.branch), severity="warning")
        return list(self.pipelines)

    @override
    def chosen(self, name: str) -> None:
        def filled(values: dict[str, str] | None) -> None:
            if values is not None:
                self.confirm(name, values)

        variables = self.pipelines[name].variables
        if variables:
            self.app.push_screen(VariablesScreen(variables), filled)
        else:
            self.confirm(name, {})

    def confirm(self, name: str, values: dict[str, str]) -> None:
        def typed(text: str | None) -> None:
            # The service refuses a wrong name before any request.
            if text is not None:
                self.fetch(lambda: run_custom_pipeline(self.repository, self.branch, name, values, text), self.started)

        self.app.push_screen(
            TextScreen(_("Type {name} and press Enter to run it on {branch}").format(name=name, branch=self.branch)),
            typed,
        )

    def started(self, pipeline: Pipeline) -> None:
        self.notify(_("Started pipeline {build_number}.").format(build_number=pipeline.build_number))
        self.app.push_screen(RunScreen(self.repository, str(pipeline.uuid)))


class VariablesScreen(ModalScreen[dict[str, str] | None]):
    BINDINGS: ClassVar = [
        Binding("escape", "cancel", _("Cancel")),
        Binding("ctrl+s", "submit", _("Continue")),
    ]

    def __init__(self, variables: list[Variable]) -> None:
        super().__init__()
        self.variables = variables
        self.fields: list[Input | Select[str]] = [
            Select(
                [(value, value) for value in variable.allowed],
                value=variable.default if variable.default in variable.allowed else variable.allowed[0],
            )
            if variable.allowed
            else Input(value=variable.default, placeholder=variable.name)
            for variable in variables
        ]

    @override
    def compose(self) -> ComposeResult:
        yield Static(_("Pipeline variables; Enter in a text field or Ctrl+S continues, Escape cancels"))
        for variable, widget in zip(self.variables, self.fields, strict=True):
            yield Static(variable.name)
            yield widget

    # Stopped so the inbox's filter handlers under this modal never see the values being typed.
    @staticmethod
    def on_input_changed(event: Input.Changed) -> None:
        event.stop()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.action_submit()

    def action_submit(self) -> None:
        self.dismiss({
            variable.name: str(widget.value) for variable, widget in zip(self.variables, self.fields, strict=True)
        })

    def action_cancel(self) -> None:
        self.dismiss(None)


class RunScreen(StepsScreen):
    BINDINGS: ClassVar = [
        Binding("r", "reload", _("Reload")),
        Binding("s", "stop", _("Stop")),
    ]

    def action_stop(self) -> None:
        self.fetch(lambda: stop_pipeline(self.repository, self.pipeline), self.stopped)

    def stopped(self, result: None) -> None:
        del result
        self.notify(_("Stop requested."))
        self.action_reload()


__all__ = [
    "BranchesScreen",
    "CustomPipelinesScreen",
    "PickerScreen",
    "RepositoriesScreen",
    "RunScreen",
    "VariablesScreen",
]

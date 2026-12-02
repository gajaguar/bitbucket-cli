from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field
from typing import TYPE_CHECKING
from typing import Any
from typing import Final

import yaml
from bitbucket.models.pipeline import PipelineCreate

from bitbucket_unofficial_cli.runtime.errors import CliError
from bitbucket_unofficial_cli.runtime.exit_codes import ExitCode
from bitbucket_unofficial_cli.services.payloads import build
from bitbucket_unofficial_cli.services.scopes import needing

if TYPE_CHECKING:
    from bitbucket.models.pipeline import Pipeline
    from bitbucket.repository import RepositoryClient

PIPELINES_FILE: Final = "bitbucket-pipelines.yml"


@dataclass(frozen=True, slots=True)
class Variable:
    name: str
    default: str = ""
    allowed: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class CustomPipeline:
    name: str
    variables: list[Variable] = field(default_factory=list)


# YAML reads `true` as a bool; Bitbucket passes the text as written.
def _text(value: object) -> str:
    if value is None:
        return ""
    return str(value).lower() if isinstance(value, bool) else str(value)


def _variables(steps: list[Any]) -> list[Variable]:
    # A custom pipeline declares its variables in a `variables` item before its steps.
    declared = next((item["variables"] for item in steps if isinstance(item, dict) and "variables" in item), None)
    return [
        Variable(
            str(entry["name"]),
            _text(entry.get("default")),
            [_text(value) for value in entry.get("allowed-values") or []],
        )
        for entry in declared or []
        if isinstance(entry, dict) and "name" in entry
    ]


def parse_custom_pipelines(text: str) -> list[CustomPipeline]:
    try:
        # safe_load resolves anchors, aliases and `<<` merge keys.
        document = yaml.safe_load(text)
    except yaml.YAMLError as error:
        message = f"Cannot read {PIPELINES_FILE}: {error}"
        raise CliError(message, exit_code=ExitCode.VALIDATION) from error
    pipelines = document.get("pipelines") if isinstance(document, dict) else None
    custom = pipelines.get("custom") if isinstance(pipelines, dict) else None
    if not isinstance(custom, dict):
        return []
    return [
        CustomPipeline(str(name), _variables(steps) if isinstance(steps, list) else [])
        for name, steps in custom.items()
    ]


def is_confirmed(typed: str, pipeline: str) -> bool:
    return typed.strip() == pipeline


def branch_names(repository: RepositoryClient) -> list[str]:
    with needing("list branches"):
        return [str(branch.name) for branch in repository.refs.branches.list()]


def load_custom_pipelines(repository: RepositoryClient, branch: str) -> list[CustomPipeline]:
    with needing("read the source"):
        content = repository.source.read(branch, PIPELINES_FILE)
    return parse_custom_pipelines(content.decode(errors="replace"))


def run_custom_pipeline(
    repository: RepositoryClient, branch: str, pipeline: str, values: dict[str, str], typed: str
) -> Pipeline:
    if not is_confirmed(typed, pipeline):
        message = f"The name typed does not match {pipeline!r}; the pipeline was not started."
        raise CliError(message, exit_code=ExitCode.USAGE)
    target = {
        "type": "pipeline_ref_target",
        "ref_type": "branch",
        "ref_name": branch,
        "selector": {"type": "custom", "pattern": pipeline},
    }
    variables = [{"key": key, "value": value} for key, value in values.items()] or None
    with needing("run the pipeline"):
        return repository.pipelines.create(build(PipelineCreate, target=target, variables=variables))


def stop_pipeline(repository: RepositoryClient, pipeline: str) -> None:
    with needing("stop the pipeline"):
        repository.pipelines.stop(pipeline)


__all__ = [
    "PIPELINES_FILE",
    "CustomPipeline",
    "Variable",
    "branch_names",
    "is_confirmed",
    "load_custom_pipelines",
    "parse_custom_pipelines",
    "run_custom_pipeline",
    "stop_pipeline",
]

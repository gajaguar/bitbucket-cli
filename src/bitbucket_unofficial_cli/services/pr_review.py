from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING
from typing import Final

from bitbucket.errors import BitbucketError
from bitbucket.models.merge import MergeParameters
from bitbucket.models.merge import MergeTaskState

from bitbucket_unofficial_cli.runtime.errors import CliError
from bitbucket_unofficial_cli.runtime.errors import describe
from bitbucket_unofficial_cli.services.payloads import build
from bitbucket_unofficial_cli.services.scopes import needing

if TYPE_CHECKING:
    from bitbucket.models.merge import MergeTaskStatus
    from bitbucket.models.pipeline import Pipeline
    from bitbucket.models.pipeline import PipelineStep
    from bitbucket.repository import RepositoryClient
    from bitbucket.resources.pull_requests import PullRequestsResource

MERGE_STRATEGIES: Final = ("merge_commit", "squash", "fast_forward")
REVIEW_ACTIONS: Final = {
    "approve the pull request": "approve",
    "withdraw the approval": "unapprove",
    "request changes": "request_changes",
    "withdraw the change request": "unrequest_changes",
}
PIPELINES_SHOWN: Final = 20


@dataclass(frozen=True, slots=True)
class PullRequestDetail:
    title: str
    state: str
    source: str
    destination: str
    description: str
    reviewers: list[tuple[str, str]]
    checks: list[tuple[str, str]]


def load_detail(repository: RepositoryClient, pr_id: int) -> PullRequestDetail:
    requests = repository.pull_requests
    with needing("read the pull request"):
        pull_request = requests.get(pr_id)
        checks = requests.mergeability_checks(pr_id)
    reviewers = [
        (
            (participant.user.display_name if participant.user else None) or "",
            participant.state.value if participant.state else "pending",
        )
        for participant in pull_request.participants or []
        if participant.role == "REVIEWER"
    ]
    source = pull_request.source
    destination = pull_request.destination
    return PullRequestDetail(
        title=pull_request.title or "",
        state=str(pull_request.state or ""),
        source=(source.branch.name if source and source.branch else None) or "",
        destination=(destination.branch.name if destination and destination.branch else None) or "",
        description=pull_request.description or "",
        reviewers=reviewers,
        checks=[
            (str(check.type or ""), f"{check.status or ''}{f': {check.message}' if check.message else ''}")
            for check in checks
        ],
    )


def review(repository: RepositoryClient, pr_id: int, action: str) -> None:
    with needing(action):
        getattr(repository.pull_requests, REVIEW_ACTIONS[action])(pr_id)


# The command and the TUI share this so both read the merge outcome the same way.
def merge_and_wait(
    requests: PullRequestsResource, pr_id: int, payload: MergeParameters | None, *, timeout: float
) -> MergeTaskStatus:
    hint = f"Run `bitbucket pr get {pr_id}` to see whether it merged."
    try:
        with needing("merge the pull request"):
            return requests.merge_and_wait(pr_id, payload, timeout=timeout)
    except BitbucketError as error:
        # Only the SDK's plain error means "no pull request and no task ID"; subclasses keep their mapping.
        if type(error) is BitbucketError:
            raise CliError(describe(error), hint=hint) from error
        raise


def merge(repository: RepositoryClient, pr_id: int, strategy: str, message: str, *, timeout: float = 60.0) -> str:
    payload = build(MergeParameters, merge_strategy=strategy, message=message or None)
    status = merge_and_wait(repository.pull_requests, pr_id, payload, timeout=timeout)
    if status.task_status is MergeTaskState.SUCCESS:
        return f"Merged pull request {pr_id}."
    message = f"The merge of pull request {pr_id} failed: {status.message or status.task_status}."
    raise CliError(message)


# Pipelines have no pull request filter, so the runs are those of the source branch, newest first.
def pull_request_pipelines(repository: RepositoryClient, branch: str) -> list[Pipeline]:
    with needing("read pipelines"):
        page = repository.pipelines.list_page(**{"target.branch": branch, "sort": "-created_on"})
    return page.items[:PIPELINES_SHOWN]


def pipeline_steps(repository: RepositoryClient, pipeline: str) -> list[PipelineStep]:
    with needing("read pipelines"):
        return list(repository.pipelines.steps(pipeline))


def step_log(repository: RepositoryClient, pipeline: str, step: str) -> str:
    with needing("read pipelines"):
        return repository.pipelines.step_log(pipeline, step).decode(errors="replace")


def pipeline_cells(pipeline: Pipeline) -> tuple[str, ...]:
    state = pipeline.state
    result = state.result if state else None
    return (
        str(pipeline.build_number or ""),
        str(state.name if state and state.name else ""),
        str(result.name if result and result.name else ""),
        str(pipeline.created_on or ""),
    )


# The step model has no `name` field; Bitbucket sends one and the model keeps extra fields.
def step_cells(step: PipelineStep) -> tuple[str, ...]:
    state = step.state
    result = state.result if state else None
    return (
        str(getattr(step, "name", None) or ""),
        str(state.name if state and state.name else ""),
        str(result.name if result and result.name else ""),
    )


__all__ = [
    "MERGE_STRATEGIES",
    "PIPELINES_SHOWN",
    "REVIEW_ACTIONS",
    "PullRequestDetail",
    "load_detail",
    "merge",
    "merge_and_wait",
    "pipeline_cells",
    "pipeline_steps",
    "pull_request_pipelines",
    "review",
    "step_cells",
    "step_log",
]

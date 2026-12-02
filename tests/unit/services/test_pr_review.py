from __future__ import annotations

import json
from typing import TYPE_CHECKING
from typing import Final

import httpx
import pytest
import respx
from bitbucket import NO_RETRY
from bitbucket import BitbucketClient
from bitbucket import ClientOptions

from bitbucket_unofficial_cli.runtime.errors import CliError
from bitbucket_unofficial_cli.runtime.exit_codes import ExitCode
from bitbucket_unofficial_cli.services.pr_review import REVIEW_ACTIONS
from bitbucket_unofficial_cli.services.pr_review import PullRequestDetail
from bitbucket_unofficial_cli.services.pr_review import load_detail
from bitbucket_unofficial_cli.services.pr_review import merge
from bitbucket_unofficial_cli.services.pr_review import pipeline_cells
from bitbucket_unofficial_cli.services.pr_review import pipeline_steps
from bitbucket_unofficial_cli.services.pr_review import pull_request_pipelines
from bitbucket_unofficial_cli.services.pr_review import review
from bitbucket_unofficial_cli.services.pr_review import step_cells
from bitbucket_unofficial_cli.services.pr_review import step_log
from tests.conftest import BASE_URL
from tests.unit.commands.support import REPOS
from tests.unit.commands.support import page

if TYPE_CHECKING:
    from bitbucket.repository import RepositoryClient

PRS: Final = f"{REPOS}/widgets/pullrequests"
PIPELINES: Final = f"{REPOS}/widgets/pipelines"
PULL_REQUEST: Final = {
    "id": 7,
    "title": "Fix it",
    "state": "OPEN",
    "description": "Why",
    "source": {"branch": {"name": "fix"}},
    "destination": {"branch": {"name": "main"}},
    "participants": [
        {"user": {"display_name": "Ann"}, "role": "REVIEWER", "approved": True, "state": "approved"},
        {"user": {"display_name": "Bob"}, "role": "REVIEWER", "approved": False},
        {"user": {"display_name": "Cy"}, "role": "PARTICIPANT", "approved": False},
    ],
}
REFUSAL: Final = {
    "type": "error",
    "error": {"message": "Your credentials lack one or more required privilege scopes."},
}


def _repository() -> RepositoryClient:
    client = BitbucketClient(access_token="tok", options=ClientOptions(base_url=BASE_URL, retry=NO_RETRY))
    return client.workspace("acme").repository("widgets")


@respx.mock
def test_the_detail_has_reviewers_and_merge_checks() -> None:
    # Arrange
    respx.get(f"{PRS}/7").mock(return_value=httpx.Response(200, json=PULL_REQUEST))
    checks = [{"type": "git_mergeability_check", "status": "FAILED", "message": "Conflicts"}]
    respx.get(f"{PRS}/7/mergeability/checks").mock(return_value=page(checks))
    # Act
    detail = load_detail(_repository(), 7)
    # Assert
    assert detail == PullRequestDetail(
        title="Fix it",
        state="OPEN",
        source="fix",
        destination="main",
        description="Why",
        reviewers=[("Ann", "approved"), ("Bob", "pending")],
        checks=[("git_mergeability_check", "FAILED: Conflicts")],
    )


@pytest.mark.parametrize(
    ("action", "method", "path"),
    [
        ("approve the pull request", "POST", "approve"),
        ("withdraw the approval", "DELETE", "approve"),
        ("request changes", "POST", "request-changes"),
        ("withdraw the change request", "DELETE", "request-changes"),
    ],
)
@respx.mock
def test_each_review_action_succeeds_then_names_its_scope(action: str, method: str, path: str) -> None:
    # Arrange
    route = respx.route(method=method, url=f"{PRS}/7/{path}")
    route.mock(
        return_value=httpx.Response(204 if method == "DELETE" else 200, json=None if method == "DELETE" else {})
    )
    # Act
    review(_repository(), 7, action)
    route.mock(return_value=httpx.Response(403, json=REFUSAL))
    with pytest.raises(CliError) as caught:
        review(_repository(), 7, action)
    # Assert
    assert action in REVIEW_ACTIONS
    assert route.call_count == 2
    assert caught.value.exit_code is ExitCode.FORBIDDEN
    assert caught.value.message.startswith(
        f"Bitbucket refused to {action}: the credential needs write:pullrequest:bitbucket (OAuth: pullrequest:write)."
    )


@respx.mock
def test_merge_handles_an_immediate_and_an_asynchronous_merge() -> None:
    # Arrange
    route = respx.post(f"{PRS}/7/merge").mock(return_value=httpx.Response(200, json=PULL_REQUEST))
    respx.get(f"{PRS}/7/merge/task-status/t1").mock(
        return_value=httpx.Response(200, json={"task_status": "SUCCESS", "merge_result": PULL_REQUEST})
    )
    # Act
    immediate = merge(_repository(), 7, "squash", "Ship it")
    route.mock(return_value=httpx.Response(202, json={"task_id": "t1"}))
    asynchronous = merge(_repository(), 7, "merge_commit", "")
    # Assert
    assert immediate == asynchronous == "Merged pull request 7."
    assert json.loads(route.calls[0].request.content) == {"merge_strategy": "squash", "message": "Ship it"}
    assert json.loads(route.calls[1].request.content) == {"merge_strategy": "merge_commit"}


@respx.mock
def test_a_failed_or_refused_merge_raises() -> None:
    # Arrange
    route = respx.post(f"{PRS}/7/merge").mock(return_value=httpx.Response(202, json={"task_id": "t1"}))
    respx.get(f"{PRS}/7/merge/task-status/t1").mock(
        return_value=httpx.Response(200, json={"task_status": "FAILED", "message": "Hook rejected"})
    )
    # Act
    with pytest.raises(CliError) as failed:
        merge(_repository(), 7, "squash", "")
    route.mock(return_value=httpx.Response(403, json=REFUSAL))
    with pytest.raises(CliError) as refused:
        merge(_repository(), 7, "squash", "")
    # Assert
    assert failed.value.message == "The merge of pull request 7 failed: Hook rejected."
    assert refused.value.exit_code is ExitCode.FORBIDDEN
    assert "merge the pull request" in refused.value.message


@respx.mock
def test_pipelines_steps_and_the_log_of_a_step() -> None:
    # Arrange
    runs = respx.get(PIPELINES).mock(
        return_value=page([
            {"uuid": "{p1}", "build_number": 12, "state": {"name": "COMPLETED", "result": {"name": "FAILED"}}}
        ])
    )
    respx.get(f"{PIPELINES}/{{p1}}/steps").mock(
        return_value=page([
            {"uuid": "{s1}", "name": "Test", "state": {"name": "COMPLETED", "result": {"name": "FAILED"}}}
        ])
    )
    respx.get(f"{PIPELINES}/{{p1}}/steps/{{s1}}/log").mock(return_value=httpx.Response(200, content=b"boom\n"))
    # Act
    pipelines = pull_request_pipelines(_repository(), "fix")
    steps = pipeline_steps(_repository(), "{p1}")
    log = step_log(_repository(), "{p1}", "{s1}")
    # Assert
    assert [pipeline_cells(pipeline) for pipeline in pipelines] == [("12", "COMPLETED", "FAILED", "")]
    assert runs.calls.last.request.url.params["target.branch"] == "fix"
    assert [step_cells(step) for step in steps] == [("Test", "COMPLETED", "FAILED")]
    assert log == "boom\n"


@respx.mock
def test_a_refused_log_names_the_pipeline_scope() -> None:
    # Arrange
    respx.get(f"{PIPELINES}/{{p1}}/steps/{{s1}}/log").mock(return_value=httpx.Response(403, json=REFUSAL))
    # Act
    with pytest.raises(CliError) as caught:
        step_log(_repository(), "{p1}", "{s1}")
    # Assert
    assert caught.value.message.startswith(
        "Bitbucket refused to read pipelines: the credential needs read:pipeline:bitbucket (OAuth: pipeline)."
    )

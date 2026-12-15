from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Final

import httpx
import pytest
import respx
from bitbucket import NO_RETRY
from bitbucket import BitbucketClient
from bitbucket import ClientOptions
from bitbucket.errors import RateLimitError
from bitbucket.models.pull_request import PullRequest
from bitbucket.models.status import PullRequestStatus

from bitbucket_unofficial_cli.runtime.errors import CliError
from bitbucket_unofficial_cli.runtime.exit_codes import ExitCode
from bitbucket_unofficial_cli.services.inbox import CLOSED_LIMIT
from bitbucket_unofficial_cli.services.inbox import CLOSED_NOTICE
from bitbucket_unofficial_cli.services.inbox import INBOX_FIELDS
from bitbucket_unofficial_cli.services.inbox import InboxFilters
from bitbucket_unofficial_cli.services.inbox import InboxRow
from bitbucket_unofficial_cli.services.inbox import apply_filters
from bitbucket_unofficial_cli.services.inbox import build_state
from bitbucket_unofficial_cli.services.inbox import closed_query
from bitbucket_unofficial_cli.services.inbox import inbox_query
from bitbucket_unofficial_cli.services.inbox import inbox_row
from bitbucket_unofficial_cli.services.inbox import load_inbox
from bitbucket_unofficial_cli.services.inbox import section
from bitbucket_unofficial_cli.services.pull_requests import FALLBACK_NOTICE
from tests.conftest import BASE_URL
from tests.conftest import USER_PAYLOAD
from tests.unit.commands.support import REPOS
from tests.unit.commands.support import page

INTERNAL: Final = "https://fake.bitbucket.test/internal/workspaces/acme/pullrequests"
STATUSES: Final = f"{REPOS}/widgets/pullrequests/7/statuses"
ME: Final = str(USER_PAYLOAD["uuid"])
OTHER: Final = "{44444444-4444-4444-4444-444444444444}"
PULL_REQUEST: Final = {
    "id": 7,
    "title": "Fix it",
    "state": "OPEN",
    "draft": True,
    "comment_count": 2,
    "task_count": 1,
    "author": {"display_name": "Ann", "uuid": OTHER},
    "destination": {"repository": {"full_name": "acme/widgets"}},
    "reviewers": [{"uuid": ME}],
    "participants": [
        {"user": {"uuid": OTHER}, "role": "REVIEWER", "approved": True},
        {"user": {"uuid": ME}, "role": "REVIEWER", "approved": False},
    ],
}
EXPECTED_ROW: Final = InboxRow(
    repository="acme/widgets",
    id=7,
    title="Fix it",
    author="Ann",
    approvals=1,
    comments=2,
    tasks=1,
    build="FAILED",
    draft=True,
    needs_my_review=True,
)


def _client() -> BitbucketClient:
    return BitbucketClient(access_token="tok", options=ClientOptions(base_url=BASE_URL, retry=NO_RETRY))


def _row(**changes: object) -> InboxRow:
    values: dict[str, object] = {
        "repository": "acme/widgets",
        "id": 1,
        "title": "Fix it",
        "author": "Ann",
        "approvals": 0,
        "comments": 0,
        "tasks": 0,
        "build": "SUCCESSFUL",
        "draft": False,
        "needs_my_review": False,
    }
    return InboxRow(**{**values, **changes})  # type: ignore[arg-type]


def test_closed_query_selects_merged_and_declined_pull_requests() -> None:
    # Arrange
    expected = f'(state="MERGED" OR state="DECLINED") AND (reviewers.uuid="{ME}" OR author.uuid="{ME}")'
    # Act
    query = closed_query(ME)
    # Assert
    assert query == expected


@pytest.mark.parametrize(
    ("state", "mine", "expected"),
    [
        ("MERGED", False, "closed"),
        ("DECLINED", True, "closed"),
        ("OPEN", True, "yours"),
        ("OPEN", False, "review"),
    ],
)
def test_section_prioritizes_closed_then_authorship(state: str, mine: bool, expected: str) -> None:
    # Arrange
    row = _row(state=state, mine=mine)
    # Act
    name = section(row)
    # Assert
    assert name == expected


def test_a_row_carries_the_branches_and_reviewer_names() -> None:
    # Arrange
    payload = {
        **PULL_REQUEST,
        "source": {"branch": {"name": "feat/x"}},
        "destination": {"branch": {"name": "main"}, "repository": {"full_name": "acme/widgets"}},
        "reviewers": [{"uuid": ME, "display_name": "Bob"}, {"uuid": OTHER, "nickname": "cy"}, {"uuid": OTHER}],
    }
    # Act
    row = inbox_row(PullRequest.model_validate(payload), me=ME, build="")
    # Assert
    assert (row.source, row.destination, row.reviewers) == ("feat/x", "main", ("Bob", "cy"))


def test_reviewer_states_stay_aligned_with_reviewer_names() -> None:
    # Arrange
    third = "{55555555-5555-5555-5555-555555555555}"
    payload = {
        **PULL_REQUEST,
        "reviewers": [
            {"uuid": ME, "display_name": "Bob"},
            {"uuid": OTHER, "nickname": "cy"},
            {"uuid": third, "display_name": "Dee"},
            {"uuid": "{66666666-6666-6666-6666-666666666666}"},
        ],
        "participants": [
            {"user": {"uuid": ME}, "approved": True, "state": "changes_requested"},
            {"user": {"uuid": OTHER}, "approved": False, "state": "changes_requested"},
            {"user": {"uuid": third}, "approved": False},
        ],
    }
    # Act
    row = inbox_row(PullRequest.model_validate(payload), me=ME, build="")
    # Assert
    assert row.reviewers == ("Bob", "cy", "Dee")
    assert row.reviewer_states == ("approved", "changes_requested", "")


def test_a_row_without_branches_or_reviewers_uses_the_defaults() -> None:
    # Arrange
    payload = {"id": 7, "title": "Fix it"}
    # Act
    row = inbox_row(PullRequest.model_validate(payload), me=ME, build="")
    # Assert
    assert (row.source, row.destination, row.reviewers) == ("", "", ())


def test_a_row_carries_authorship_state_and_update_time() -> None:
    # Arrange
    updated = "2026-01-02T03:04:05+00:00"
    payload = {
        **PULL_REQUEST,
        "author": {"display_name": "Ann", "uuid": ME},
        "state": "MERGED",
        "updated_on": updated,
    }
    # Act
    row = inbox_row(PullRequest.model_validate(payload), me=ME, build="")
    # Assert
    assert row.mine
    assert row.state == "MERGED"
    assert row.updated == datetime.fromisoformat(updated)


@respx.mock
def test_both_data_paths_build_the_same_inbox() -> None:
    # Arrange
    respx.get(f"{BASE_URL}/user").mock(return_value=httpx.Response(200, json=USER_PAYLOAD))
    respx.get(INTERNAL, params={"q": closed_query(ME)}).mock(return_value=page([]))
    internal = respx.get(INTERNAL).mock(return_value=page([PULL_REQUEST]))
    respx.get(REPOS).mock(return_value=page([{"full_name": "acme/widgets"}]))
    repo_route = respx.get(f"{REPOS}/widgets/pullrequests").mock(return_value=page([PULL_REQUEST]))
    respx.get(STATUSES).mock(return_value=page([{"state": "SUCCESSFUL"}, {"state": "FAILED"}]))
    notices: list[str] = []
    # Act
    fast = load_inbox(_client(), "acme", notify=notices.append)
    internal.mock(return_value=httpx.Response(500))
    slow = load_inbox(_client(), "acme", notify=notices.append)
    # Assert
    assert fast == slow == [EXPECTED_ROW]
    assert notices == [FALLBACK_NOTICE]
    assert internal.calls[0].request.url.params["q"] == inbox_query(ME)
    assert internal.calls[0].request.url.params["fields"] == INBOX_FIELDS
    assert repo_route.calls.last.request.url.params["q"] == inbox_query(ME)


@respx.mock
def test_a_repeated_pull_request_is_listed_once() -> None:
    # Arrange
    respx.get(f"{BASE_URL}/user").mock(return_value=httpx.Response(200, json=USER_PAYLOAD))
    respx.get(INTERNAL).mock(return_value=page([PULL_REQUEST, PULL_REQUEST]))
    statuses = respx.get(STATUSES).mock(return_value=page([{"state": "FAILED"}]))
    # Act
    rows = load_inbox(_client(), "acme", notify=print)
    # Assert
    assert rows == [EXPECTED_ROW]
    assert statuses.call_count == 1


@respx.mock
def test_open_rows_precede_closed_rows_without_build_requests() -> None:
    # Arrange
    respx.get(f"{BASE_URL}/user").mock(return_value=httpx.Response(200, json=USER_PAYLOAD))
    respx.get(INTERNAL, params={"q": inbox_query(ME)}).mock(return_value=page([PULL_REQUEST]))
    closed = respx.get(INTERNAL, params={"q": closed_query(ME)}).mock(
        return_value=page([
            {**PULL_REQUEST, "id": 8, "state": "MERGED"},
            {**PULL_REQUEST, "id": 9, "state": "DECLINED"},
        ])
    )
    respx.get(STATUSES).mock(return_value=page([{"state": "SUCCESSFUL"}, {"state": "FAILED"}]))
    # Act
    rows = load_inbox(_client(), "acme", notify=print)
    # Assert
    assert rows == [
        EXPECTED_ROW,
        replace(EXPECTED_ROW, id=8, state="MERGED", build=""),
        replace(EXPECTED_ROW, id=9, state="DECLINED", build=""),
    ]
    assert closed.calls.last.request.url.params["sort"] == "-updated_on"
    assert closed.calls.last.request.url.params["fields"] == INBOX_FIELDS


@respx.mock
def test_closed_rows_are_capped_at_the_limit() -> None:
    # Arrange
    respx.get(f"{BASE_URL}/user").mock(return_value=httpx.Response(200, json=USER_PAYLOAD))
    respx.get(INTERNAL, params={"q": inbox_query(ME)}).mock(return_value=page([]))
    respx.get(INTERNAL, params={"q": closed_query(ME)}).mock(
        return_value=page([{**PULL_REQUEST, "id": number, "state": "MERGED"} for number in range(25)])
    )
    # Act
    rows = load_inbox(_client(), "acme", notify=print)
    # Assert
    assert len(rows) == CLOSED_LIMIT
    assert [row.id for row in rows] == list(range(CLOSED_LIMIT))
    assert all(row.state == "MERGED" and not row.build for row in rows)


@respx.mock
def test_a_failed_closed_request_returns_open_rows_and_notifies() -> None:
    # Arrange
    respx.get(f"{BASE_URL}/user").mock(return_value=httpx.Response(200, json=USER_PAYLOAD))
    respx.get(INTERNAL, params={"q": inbox_query(ME)}).mock(return_value=page([PULL_REQUEST]))
    respx.get(INTERNAL, params={"q": closed_query(ME)}).mock(return_value=httpx.Response(500))
    respx.get(STATUSES).mock(return_value=page([{"state": "SUCCESSFUL"}, {"state": "FAILED"}]))
    notices: list[str] = []
    # Act
    rows = load_inbox(_client(), "acme", notify=notices.append)
    # Assert
    assert rows == [EXPECTED_ROW]
    assert notices == [CLOSED_NOTICE]


@respx.mock
def test_a_rate_limited_closed_request_reaches_the_retry_of_the_app() -> None:
    # Arrange
    respx.get(f"{BASE_URL}/user").mock(return_value=httpx.Response(200, json=USER_PAYLOAD))
    respx.get(INTERNAL, params={"q": inbox_query(ME)}).mock(return_value=page([PULL_REQUEST]))
    respx.get(INTERNAL, params={"q": closed_query(ME)}).mock(
        return_value=httpx.Response(429, headers={"Retry-After": "7"})
    )
    respx.get(STATUSES).mock(return_value=page([]))
    # Act
    with pytest.raises(RateLimitError) as caught:
        load_inbox(_client(), "acme", notify=print)
    # Assert
    assert caught.value.retry_after == 7


@respx.mock
def test_a_refused_closed_request_returns_open_rows_and_notifies() -> None:
    # Arrange
    respx.get(f"{BASE_URL}/user").mock(return_value=httpx.Response(200, json=USER_PAYLOAD))
    respx.get(INTERNAL, params={"q": inbox_query(ME)}).mock(return_value=page([PULL_REQUEST]))
    respx.get(INTERNAL, params={"q": closed_query(ME)}).mock(return_value=httpx.Response(403, json={"type": "error"}))
    respx.get(STATUSES).mock(return_value=page([{"state": "SUCCESSFUL"}, {"state": "FAILED"}]))
    notices: list[str] = []
    # Act
    rows = load_inbox(_client(), "acme", notify=notices.append)
    # Assert
    assert rows == [EXPECTED_ROW]
    assert notices == [CLOSED_NOTICE]


@respx.mock
def test_a_refused_request_names_the_action_and_the_scope() -> None:
    # Arrange
    respx.get(f"{BASE_URL}/user").mock(return_value=httpx.Response(200, json=USER_PAYLOAD))
    respx.get(INTERNAL).mock(return_value=page([PULL_REQUEST]))
    refusal = {"type": "error", "error": {"message": "Your credentials lack one or more required privilege scopes."}}
    respx.get(STATUSES).mock(return_value=httpx.Response(403, json=refusal))
    # Act
    with pytest.raises(CliError) as caught:
        load_inbox(_client(), "acme", notify=print)
    # Assert
    assert caught.value.exit_code is ExitCode.FORBIDDEN
    assert caught.value.message == (
        "Bitbucket refused to read build statuses: the credential needs read:pullrequest:bitbucket "
        "(OAuth: pullrequest). Bitbucket says: Your credentials lack one or more required privilege scopes."
    )


@pytest.mark.parametrize(
    ("states", "expected"),
    [
        ([], ""),
        (["SUCCESSFUL"], "SUCCESSFUL"),
        (["SUCCESSFUL", "INPROGRESS"], "INPROGRESS"),
        (["INPROGRESS", "STOPPED"], "STOPPED"),
        (["STOPPED", "FAILED", "SUCCESSFUL"], "FAILED"),
    ],
)
def test_the_worst_build_state_wins(states: list[str], expected: str) -> None:
    # Arrange
    statuses = [PullRequestStatus.model_validate({"state": state}) for state in states]
    # Act
    state = build_state(statuses)
    # Assert
    assert state == expected


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        (InboxFilters(), [1, 2, 3, 4, 5]),
        (InboxFilters(needs_my_review=True), [2]),
        (InboxFilters(successful_builds=True), [1, 2, 4, 5]),
        (InboxFilters(tasks_resolved=True), [1, 2, 3, 5]),
        (InboxFilters(exclude_drafts=True), [1, 2, 3, 4]),
        (InboxFilters(text="Gadgets"), [5]),
        (InboxFilters(successful_builds=True, tasks_resolved=True, exclude_drafts=True), [1, 2]),
    ],
)
def test_filters_keep_the_matching_pull_requests(filters: InboxFilters, expected: list[int]) -> None:
    # Arrange
    rows = [
        _row(id=1),
        _row(id=2, needs_my_review=True),
        _row(id=3, build="FAILED"),
        _row(id=4, tasks=2),
        _row(id=5, draft=True, repository="acme/gadgets"),
    ]
    # Act
    kept = apply_filters(rows, filters)
    # Assert
    assert [row.id for row in kept] == expected

from __future__ import annotations

import json
from typing import TYPE_CHECKING
from typing import Any
from typing import Final

import httpx
import pytest
import respx
from bitbucket import NO_RETRY
from bitbucket import BitbucketClient
from bitbucket import ClientOptions
from bitbucket.models.comment import PullRequestComment

from bitbucket_unofficial_cli.runtime.errors import CliError
from bitbucket_unofficial_cli.services.pr_threads import add_comment
from bitbucket_unofficial_cli.services.pr_threads import add_task
from bitbucket_unofficial_cli.services.pr_threads import comment_cells
from bitbucket_unofficial_cli.services.pr_threads import delete_comment
from bitbucket_unofficial_cli.services.pr_threads import delete_task
from bitbucket_unofficial_cli.services.pr_threads import edit_comment
from bitbucket_unofficial_cli.services.pr_threads import edit_task
from bitbucket_unofficial_cli.services.pr_threads import group_threads
from bitbucket_unofficial_cli.services.pr_threads import is_mine
from bitbucket_unofficial_cli.services.pr_threads import load_tasks
from bitbucket_unofficial_cli.services.pr_threads import load_threads
from bitbucket_unofficial_cli.services.pr_threads import location
from bitbucket_unofficial_cli.services.pr_threads import reopen_thread
from bitbucket_unofficial_cli.services.pr_threads import resolve_thread
from bitbucket_unofficial_cli.services.pr_threads import set_task_state
from bitbucket_unofficial_cli.services.pr_threads import task_cells
from tests.conftest import BASE_URL
from tests.unit.commands.support import REPOS
from tests.unit.commands.support import page

if TYPE_CHECKING:
    from collections.abc import Callable

    from bitbucket.repository import RepositoryClient

PR: Final = f"{REPOS}/widgets/pullrequests/7"
ME: Final = "{me}"
COMMENTS: Final = [
    {
        "id": 1,
        "content": {"raw": "Why?\nMore"},
        "user": {"uuid": "{ann}", "display_name": "Ann"},
        "inline": {"path": "a.py", "to": 4},
        "resolution": {"type": "comment_resolution"},
    },
    {"id": 2, "content": {"raw": "Because"}, "user": {"uuid": ME, "display_name": "Me"}, "parent": {"id": 1}},
    {"id": 3, "content": {"raw": "Really"}, "user": {"uuid": "{ann}", "display_name": "Ann"}, "parent": {"id": 2}},
    {"id": 4, "content": {"raw": "Nit"}, "user": {"uuid": ME, "display_name": "Me"}, "deleted": True},
]


def _repository() -> RepositoryClient:
    client = BitbucketClient(access_token="tok", options=ClientOptions(base_url=BASE_URL, retry=NO_RETRY))
    return client.workspace("acme").repository("widgets")


def _comment(payload: dict[str, Any]) -> PullRequestComment:
    return PullRequestComment.model_validate(payload)


@respx.mock
def test_threads_group_replies_under_the_comment_that_started_them() -> None:
    # Arrange
    respx.get(f"{PR}/comments").mock(return_value=page(COMMENTS))
    # Act
    threads = load_threads(_repository(), 7)
    # Assert
    assert [(thread.root.id, [reply.id for reply in thread.replies]) for thread in threads] == [(1, [2, 3]), (4, [])]
    assert comment_cells(threads[0].root, marker="▸ 2") == ("▸ 2", "Ann", "a.py:4", "Why?", "resolved")
    assert comment_cells(threads[1].root) == ("", "Me", "", "(deleted)", "")


def test_a_thread_whose_parent_is_missing_starts_its_own() -> None:
    # Arrange
    orphan = _comment({"id": 5, "parent": {"id": 99}})
    # Act
    threads = group_threads([orphan])
    # Assert
    assert [thread.root.id for thread in threads] == [5]


@pytest.mark.parametrize(
    ("inline", "expected"),
    [
        (None, ""),
        ({"path": "a.py"}, "a.py"),
        ({"path": "a.py", "to": 4, "from": 3}, "a.py:4"),
        ({"path": "a.py", "from": 3}, "a.py:3"),
    ],
)
def test_location_is_file_and_line(inline: dict[str, Any] | None, expected: str) -> None:
    # Arrange
    comment = _comment({"id": 1, "inline": inline})
    # Act
    found = location(comment)
    # Assert
    assert found == expected


def test_only_my_comments_that_still_exist_are_mine() -> None:
    # Arrange
    mine, theirs, deleted, anonymous = (_comment(payload) for payload in [COMMENTS[1], COMMENTS[0], COMMENTS[3], {}])
    # Act
    found = [is_mine(comment, ME) for comment in (mine, theirs, deleted, anonymous)]
    # Assert
    assert found == [True, False, False, False]


@pytest.mark.parametrize(
    ("method", "path", "call", "body"),
    [
        ("POST", "/comments", lambda repo: add_comment(repo, 7, "Hi"), {"content": {"raw": "Hi"}}),
        (
            "POST",
            "/comments",
            lambda repo: add_comment(repo, 7, "Hi", 1),
            {"content": {"raw": "Hi"}, "parent": {"id": 1}},
        ),
        ("PUT", "/comments/2", lambda repo: edit_comment(repo, 7, 2, "New"), {"content": {"raw": "New"}}),
        ("DELETE", "/comments/2", lambda repo: delete_comment(repo, 7, 2), None),
        ("POST", "/comments/1/resolve", lambda repo: resolve_thread(repo, 7, 1), None),
        ("DELETE", "/comments/1/resolve", lambda repo: reopen_thread(repo, 7, 1), None),
        ("POST", "/tasks", lambda repo: add_task(repo, 7, "Do"), {"content": {"raw": "Do"}}),
        ("PUT", "/tasks/3", lambda repo: edit_task(repo, 7, 3, "Redo"), {"content": {"raw": "Redo"}}),
        ("PUT", "/tasks/3", lambda repo: set_task_state(repo, 7, 3, "RESOLVED"), {"state": "RESOLVED"}),
        ("PUT", "/tasks/3", lambda repo: set_task_state(repo, 7, 3, "UNRESOLVED"), {"state": "UNRESOLVED"}),
        ("DELETE", "/tasks/3", lambda repo: delete_task(repo, 7, 3), None),
    ],
)
@respx.mock
def test_each_action_sends_its_request(
    method: str, path: str, call: Callable[[RepositoryClient], None], body: dict[str, object] | None
) -> None:
    # Arrange
    route = respx.route(method=method, url=f"{PR}{path}").mock(
        return_value=httpx.Response(204) if method == "DELETE" else httpx.Response(200, json={"id": 1})
    )
    # Act
    call(_repository())
    # Assert
    assert route.called
    sent = route.calls.last.request.content
    assert (json.loads(sent) if sent else None) == body


@respx.mock
def test_tasks_load_with_their_cells() -> None:
    # Arrange
    task = {"id": 3, "state": "UNRESOLVED", "content": {"raw": "Do"}, "creator": {"display_name": "Ann"}}
    respx.get(f"{PR}/tasks").mock(return_value=page([task]))
    # Act
    tasks = load_tasks(_repository(), 7)
    # Assert
    assert [task_cells(found) for found in tasks] == [("UNRESOLVED", "Do", "Ann")]


@respx.mock
def test_a_refusal_names_the_action_and_its_scope() -> None:
    # Arrange
    respx.post(f"{PR}/comments/1/resolve").mock(return_value=httpx.Response(403, json={"error": {"message": "No"}}))
    # Act
    with pytest.raises(CliError) as caught:
        resolve_thread(_repository(), 7, 1)
    # Assert
    assert "resolve the thread" in caught.value.message
    assert "write:pullrequest:bitbucket" in caught.value.message

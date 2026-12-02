from __future__ import annotations

from typing import TYPE_CHECKING
from typing import Final

import httpx
import pytest
import respx
from bitbucket import NO_RETRY
from bitbucket import BitbucketClient
from bitbucket import ClientOptions

from bitbucket_unofficial_cli.services.pull_requests import FALLBACK_NOTICE
from bitbucket_unofficial_cli.services.pull_requests import workspace_pull_requests
from tests.conftest import BASE_URL
from tests.unit.commands.support import REPOS
from tests.unit.commands.support import page

if TYPE_CHECKING:
    from bitbucket.workspace import WorkspaceClient

INTERNAL: Final = "https://fake.bitbucket.test/internal/workspaces/acme/pullrequests"
QUERY: Final = 'state="OPEN" AND reviewers.uuid="{u}"'
WIDGETS_PR: Final = {"id": 7, "title": "Fix it", "state": "OPEN"}
GADGETS_PR: Final = {"id": 3, "title": "Add it", "state": "OPEN"}


@pytest.fixture(name="workspace")
def workspace_fixture() -> WorkspaceClient:
    client = BitbucketClient(access_token="tok", options=ClientOptions(base_url=BASE_URL, retry=NO_RETRY))
    return client.workspace("acme")


def _mock_repositories() -> list[respx.Route]:
    respx.get(REPOS).mock(return_value=page([{"full_name": "acme/widgets"}, {"full_name": "acme/gadgets"}]))
    return [
        respx.get(f"{REPOS}/widgets/pullrequests").mock(return_value=page([WIDGETS_PR])),
        respx.get(f"{REPOS}/gadgets/pullrequests").mock(return_value=page([GADGETS_PR])),
    ]


@respx.mock
def test_both_paths_return_the_same_pull_requests(workspace: WorkspaceClient) -> None:
    # Arrange
    internal = respx.get(INTERNAL).mock(return_value=page([WIDGETS_PR, GADGETS_PR]))
    repo_routes = _mock_repositories()
    notices: list[str] = []
    # Act
    fast = workspace_pull_requests(workspace, notify=notices.append, q=QUERY)
    internal.mock(return_value=httpx.Response(403, json={"error": {"message": "no"}}))
    slow = workspace_pull_requests(workspace, notify=notices.append, q=QUERY)
    # Assert
    assert sorted(pr.id for pr in fast) == sorted(pr.id for pr in slow) == [3, 7]
    assert notices == [FALLBACK_NOTICE]
    assert internal.calls[0].request.url.params["q"] == QUERY
    expected = httpx.QueryParams([
        ("q", QUERY),
        *(("state", state) for state in ("OPEN", "MERGED", "DECLINED", "SUPERSEDED")),
    ])
    assert [route.calls.last.request.url.params for route in repo_routes] == [expected, expected]

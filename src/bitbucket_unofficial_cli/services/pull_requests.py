from __future__ import annotations

from typing import TYPE_CHECKING
from typing import Final

from bitbucket.errors import BitbucketError

from bitbucket_unofficial_cli.services.listing import filters

if TYPE_CHECKING:
    from collections.abc import Callable

    from bitbucket.models.pull_request import PullRequest
    from bitbucket.workspace import WorkspaceClient

# The repository route returns only OPEN pull requests unless `state` says otherwise; asking for
# every state leaves the filtering to `q`, as on the internal route, which ignores `state`.
_ALL_STATES: Final = ["OPEN", "MERGED", "DECLINED", "SUPERSEDED"]
FALLBACK_NOTICE: Final = (
    "The workspace pull request query failed; querying each repository instead, which is much slower."
)


# The internal route is undocumented and can break without notice, so a failure falls back to one
# query per repository. The list is materialized so the failure surfaces here, not mid-iteration.
def repository_slugs(workspace: WorkspaceClient) -> list[str]:
    # The read model has no `slug`; `full_name` is `workspace/slug`.
    return [str(repository.full_name).rpartition("/")[2] for repository in workspace.repositories.list()]


def workspace_pull_requests(
    workspace: WorkspaceClient,
    *,
    notify: Callable[[str], None],
    q: str | None = None,
    sort: str | None = None,
    fields: str | None = None,
) -> list[PullRequest]:
    try:
        return list(workspace.internal_pull_requests(q=q, sort=sort, fields=fields))
    except BitbucketError:
        notify(FALLBACK_NOTICE)
    params = filters(q=q, sort=sort, fields=fields, state=_ALL_STATES)
    return [
        pull_request
        for slug in repository_slugs(workspace)
        for pull_request in workspace.repository(slug).pull_requests.list(**params)
    ]


__all__ = ["FALLBACK_NOTICE", "repository_slugs", "workspace_pull_requests"]

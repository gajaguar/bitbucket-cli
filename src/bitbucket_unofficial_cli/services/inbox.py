from __future__ import annotations

from dataclasses import dataclass
from dataclasses import replace
from typing import TYPE_CHECKING
from typing import Final

from bitbucket.errors import BitbucketError
from bitbucket.errors import RateLimitError

from bitbucket_unofficial_cli.services.pr_threads import current_user
from bitbucket_unofficial_cli.services.pull_requests import workspace_pull_requests
from bitbucket_unofficial_cli.services.scopes import needing

if TYPE_CHECKING:
    from collections.abc import Callable
    from collections.abc import Iterable
    from datetime import datetime

    from bitbucket import BitbucketClient
    from bitbucket.models.pull_request import PullRequest
    from bitbucket.models.pull_request import PullRequestEndpoint
    from bitbucket.models.status import PullRequestStatus

# Without these the internal route returns no repository to fetch statuses from, and no
# participants to tell whether I already approved.
INBOX_FIELDS: Final = (
    "+values.destination.repository.full_name,+values.source.branch.name,+values.destination.branch.name,+values.participants,"
    "+values.reviewers,+values.draft,+values.comment_count,+values.task_count,"
    "+values.updated_on,+values.state"
)
CLOSED_LIMIT: Final = 20
CLOSED_NOTICE: Final = "Recently closed pull requests could not be loaded."
SECTIONS: Final = ("review", "yours", "closed")
# Worst first: one failed build makes the pull request's build failed.
_BUILD_PRECEDENCE: Final = ("FAILED", "STOPPED", "INPROGRESS")
SUCCESSFUL: Final = "SUCCESSFUL"


@dataclass(frozen=True, slots=True)
class InboxRow:
    repository: str
    id: int
    title: str
    author: str
    approvals: int
    comments: int
    tasks: int
    build: str
    draft: bool
    needs_my_review: bool
    source: str = ""
    destination: str = ""
    reviewers: tuple[str, ...] = ()
    reviewer_states: tuple[str, ...] = ()
    state: str = "OPEN"
    mine: bool = False
    updated: datetime | None = None


@dataclass(frozen=True, slots=True)
class InboxFilters:
    needs_my_review: bool = False
    successful_builds: bool = False
    tasks_resolved: bool = False
    exclude_drafts: bool = False
    text: str = ""


def inbox_query(me: str) -> str:
    return f'state="OPEN" AND (reviewers.uuid="{me}" OR author.uuid="{me}")'


def closed_query(me: str) -> str:
    return f'(state="MERGED" OR state="DECLINED") AND (reviewers.uuid="{me}" OR author.uuid="{me}")'


def section(row: InboxRow) -> str:
    if row.state in {"MERGED", "DECLINED"}:
        return "closed"
    return "yours" if row.mine else "review"


def build_state(statuses: Iterable[PullRequestStatus]) -> str:
    states = {status.state for status in statuses}
    return next((state for state in _BUILD_PRECEDENCE if state in states), SUCCESSFUL if states else "")


def _branch(endpoint: PullRequestEndpoint | None) -> str:
    return (endpoint.branch.name if endpoint and endpoint.branch else None) or ""


# Done here because Bitbucket rejects `participants.approved` in `q`.
def inbox_row(pull_request: PullRequest, *, me: str, build: str) -> InboxRow:
    participants = pull_request.participants or []
    reviewer = any(str(account.uuid) == me for account in pull_request.reviewers or [])
    approved_by_me = any(
        participant.approved and participant.user and str(participant.user.uuid) == me for participant in participants
    )
    participants_by_uuid = {
        str(participant.user.uuid): participant for participant in participants if participant.user
    }
    reviewers = []
    reviewer_states = []
    for account in pull_request.reviewers or []:
        name = account.display_name or account.nickname
        if not name:
            continue
        reviewers.append(name)
        participant = participants_by_uuid.get(str(account.uuid))
        reviewer_state = ""
        if participant and participant.approved:
            reviewer_state = "approved"
        elif participant and participant.state == "changes_requested":
            reviewer_state = "changes_requested"
        reviewer_states.append(reviewer_state)
    destination = pull_request.destination
    repository = destination.repository if destination else None
    source = pull_request.source
    return InboxRow(
        repository=str(repository.full_name) if repository else "",
        id=int(pull_request.id or 0),
        title=pull_request.title or "",
        author=(pull_request.author.display_name if pull_request.author else None) or "",
        approvals=sum(1 for participant in participants if participant.approved),
        comments=pull_request.comment_count or 0,
        tasks=pull_request.task_count or 0,
        build=build,
        draft=bool(pull_request.draft),
        needs_my_review=reviewer and not approved_by_me,
        source=_branch(source),
        destination=_branch(destination),
        reviewers=tuple(reviewers),
        reviewer_states=tuple(reviewer_states),
        state=pull_request.state or "OPEN",
        mine=bool(pull_request.author and str(pull_request.author.uuid) == me),
        updated=pull_request.updated_on,
    )


# Bitbucket's specification describes `task_count` as the number of open tasks, so 0 means resolved.
def matches(row: InboxRow, filters: InboxFilters) -> bool:
    text = filters.text.casefold()
    return (
        (not filters.needs_my_review or row.needs_my_review)
        and (not filters.successful_builds or row.build == SUCCESSFUL)
        and (not filters.tasks_resolved or row.tasks == 0)
        and (not filters.exclude_drafts or not row.draft)
        and (not text or any(text in value.casefold() for value in (row.repository, row.title, row.author)))
    )


def apply_filters(rows: Iterable[InboxRow], filters: InboxFilters) -> list[InboxRow]:
    return [row for row in rows if matches(row, filters)]


# shortcut: one statuses request per pull request, made in sequence; run them concurrently if a
# refresh grows too slow.
def load_inbox(client: BitbucketClient, workspace: str, *, notify: Callable[[str], None]) -> list[InboxRow]:
    me = current_user(client)
    ws = client.workspace(workspace)
    with needing("list pull requests"):
        pull_requests = workspace_pull_requests(ws, notify=notify, q=inbox_query(me), fields=INBOX_FIELDS)
    # The internal route can return the same pull request several times.
    unique = {(row.repository, row.id): row for row in (inbox_row(item, me=me, build="") for item in pull_requests)}
    rows = []
    for _, row in sorted(unique.items()):
        slug = row.repository.rpartition("/")[2]
        with needing("read build statuses"):
            statuses = ws.repository(slug).pull_requests.statuses(row.id).list()
            rows.append(replace(row, build=build_state(statuses)))
    # A refused or failed closed query must not hide the open rows; a rate limit still goes to the app's retry.
    closed_rows: dict[tuple[str, int], InboxRow] = {}
    try:
        for item in ws.internal_pull_requests(q=closed_query(me), sort="-updated_on", fields=INBOX_FIELDS):
            row = inbox_row(item, me=me, build="")
            if (row.repository, row.id) not in unique:
                closed_rows[row.repository, row.id] = row
            if len(closed_rows) == CLOSED_LIMIT:
                break
    except RateLimitError:
        raise
    except BitbucketError:
        notify(CLOSED_NOTICE)
        return rows
    return [*rows, *closed_rows.values()]


__all__ = [
    "CLOSED_LIMIT",
    "CLOSED_NOTICE",
    "INBOX_FIELDS",
    "SECTIONS",
    "SUCCESSFUL",
    "InboxFilters",
    "InboxRow",
    "apply_filters",
    "build_state",
    "closed_query",
    "inbox_query",
    "inbox_row",
    "load_inbox",
    "matches",
    "section",
]

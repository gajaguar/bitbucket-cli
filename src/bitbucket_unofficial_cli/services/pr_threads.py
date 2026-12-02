from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field
from typing import TYPE_CHECKING

from bitbucket.models.comment import CommentCreate
from bitbucket.models.comment import CommentUpdate
from bitbucket.models.task import TaskCreate
from bitbucket.models.task import TaskUpdate

from bitbucket_unofficial_cli.services.scopes import needing

if TYPE_CHECKING:
    from collections.abc import Iterable

    from bitbucket import BitbucketClient
    from bitbucket.models.comment import PullRequestComment
    from bitbucket.models.task import Task
    from bitbucket.models.task import TaskState
    from bitbucket.repository import RepositoryClient


@dataclass(frozen=True, slots=True)
class Thread:
    root: PullRequestComment
    replies: list[PullRequestComment] = field(default_factory=list)


def group_threads(comments: Iterable[PullRequestComment]) -> list[Thread]:
    by_id = {comment.id: comment for comment in comments}
    threads: dict[object, Thread] = {}
    for comment in by_id.values():
        root = comment
        # A reply to a reply belongs to the thread of the comment that started it.
        while root.parent is not None and root.parent.id in by_id:
            root = by_id[root.parent.id]
        thread = threads.setdefault(root.id, Thread(root))
        if comment is not root:
            thread.replies.append(comment)
    return list(threads.values())


def location(comment: PullRequestComment) -> str:
    inline = comment.inline
    if inline is None or not inline.path:
        return ""
    line = inline.to if inline.to is not None else inline.from_
    return inline.path if line is None else f"{inline.path}:{line}"


def is_mine(comment: PullRequestComment, me: str) -> bool:
    return comment.user is not None and str(comment.user.uuid) == me and not comment.deleted


def comment_cells(comment: PullRequestComment, *, marker: str = "") -> tuple[str, ...]:
    text = "(deleted)" if comment.deleted else (comment.content.raw if comment.content else None) or ""
    return (
        marker,
        (comment.user.display_name if comment.user else None) or "",
        location(comment),
        text.splitlines()[0] if text else "",
        "resolved" if comment.resolution else "",
    )


def task_cells(task: Task) -> tuple[str, ...]:
    return (
        task.state or "",
        (task.content.raw if task.content else None) or "",
        (task.creator.display_name if task.creator else None) or "",
    )


def current_user(client: BitbucketClient) -> str:
    with needing("read your account"):
        return str(client.user.me().uuid)


def load_threads(repository: RepositoryClient, pr_id: int) -> list[Thread]:
    with needing("read the comments"):
        return group_threads(repository.pull_requests.comments(pr_id).list())


def add_comment(repository: RepositoryClient, pr_id: int, text: str, parent: int | None = None) -> None:
    payload = CommentCreate.model_validate({"content": {"raw": text}} | ({"parent": {"id": parent}} if parent else {}))
    with needing("add the comment"):
        repository.pull_requests.comments(pr_id).create(payload)


def edit_comment(repository: RepositoryClient, pr_id: int, comment_id: int, text: str) -> None:
    payload = CommentUpdate.model_validate({"content": {"raw": text}})
    with needing("edit the comment"):
        repository.pull_requests.comments(pr_id).update(comment_id, payload)


def delete_comment(repository: RepositoryClient, pr_id: int, comment_id: int) -> None:
    with needing("delete the comment"):
        repository.pull_requests.comments(pr_id).delete(comment_id)


def resolve_thread(repository: RepositoryClient, pr_id: int, comment_id: int) -> None:
    with needing("resolve the thread"):
        repository.pull_requests.comments(pr_id).resolve(comment_id)


def reopen_thread(repository: RepositoryClient, pr_id: int, comment_id: int) -> None:
    with needing("reopen the thread"):
        repository.pull_requests.comments(pr_id).unresolve(comment_id)


def load_tasks(repository: RepositoryClient, pr_id: int) -> list[Task]:
    with needing("read the tasks"):
        return list(repository.pull_requests.tasks(pr_id).list())


def add_task(repository: RepositoryClient, pr_id: int, text: str) -> None:
    payload = TaskCreate.model_validate({"content": {"raw": text}})
    with needing("add the task"):
        repository.pull_requests.tasks(pr_id).create(payload)


def edit_task(repository: RepositoryClient, pr_id: int, task_id: int, text: str) -> None:
    payload = TaskUpdate.model_validate({"content": {"raw": text}})
    with needing("edit the task"):
        repository.pull_requests.tasks(pr_id).update(task_id, payload)


def set_task_state(repository: RepositoryClient, pr_id: int, task_id: int, state: TaskState) -> None:
    with needing("resolve the task" if state == "RESOLVED" else "reopen the task"):
        repository.pull_requests.tasks(pr_id).update(task_id, TaskUpdate(state=state))


def delete_task(repository: RepositoryClient, pr_id: int, task_id: int) -> None:
    with needing("delete the task"):
        repository.pull_requests.tasks(pr_id).delete(task_id)


__all__ = [
    "Thread",
    "add_comment",
    "add_task",
    "comment_cells",
    "current_user",
    "delete_comment",
    "delete_task",
    "edit_comment",
    "edit_task",
    "group_threads",
    "is_mine",
    "load_tasks",
    "load_threads",
    "location",
    "reopen_thread",
    "resolve_thread",
    "set_task_state",
    "task_cells",
]

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING
from typing import Final

from bitbucket.errors import ForbiddenError

from bitbucket_unofficial_cli.runtime.errors import CliError
from bitbucket_unofficial_cli.runtime.exit_codes import ExitCode

if TYPE_CHECKING:
    from collections.abc import Generator

# The SDK flattens a 403's `detail` to a string, so the scope each action needs is kept here:
# the API token scope first, then the OAuth consumer permission.
ACTION_SCOPES: Final = {
    "read your account": "read:user:bitbucket (OAuth: account)",
    "list pull requests": "read:repository:bitbucket and read:pullrequest:bitbucket (OAuth: pullrequest)",
    "read build statuses": "read:pullrequest:bitbucket (OAuth: pullrequest)",
    "read the pull request": "read:pullrequest:bitbucket (OAuth: pullrequest)",
    "approve the pull request": "write:pullrequest:bitbucket (OAuth: pullrequest:write)",
    "withdraw the approval": "write:pullrequest:bitbucket (OAuth: pullrequest:write)",
    "request changes": "write:pullrequest:bitbucket (OAuth: pullrequest:write)",
    "withdraw the change request": "write:pullrequest:bitbucket (OAuth: pullrequest:write)",
    "merge the pull request": "write:pullrequest:bitbucket (OAuth: pullrequest:write)",
    "read the comments": "read:pullrequest:bitbucket (OAuth: pullrequest)",
    "add the comment": "write:pullrequest:bitbucket (OAuth: pullrequest:write)",
    "edit the comment": "write:pullrequest:bitbucket (OAuth: pullrequest:write)",
    "delete the comment": "write:pullrequest:bitbucket (OAuth: pullrequest:write)",
    "resolve the thread": "write:pullrequest:bitbucket (OAuth: pullrequest:write)",
    "reopen the thread": "write:pullrequest:bitbucket (OAuth: pullrequest:write)",
    "read the tasks": "read:pullrequest:bitbucket (OAuth: pullrequest)",
    "add the task": "write:pullrequest:bitbucket (OAuth: pullrequest:write)",
    "edit the task": "write:pullrequest:bitbucket (OAuth: pullrequest:write)",
    "resolve the task": "write:pullrequest:bitbucket (OAuth: pullrequest:write)",
    "reopen the task": "write:pullrequest:bitbucket (OAuth: pullrequest:write)",
    "delete the task": "write:pullrequest:bitbucket (OAuth: pullrequest:write)",
    "read pipelines": "read:pipeline:bitbucket (OAuth: pipeline)",
    "list repositories": "read:repository:bitbucket (OAuth: repository)",
    "list branches": "read:repository:bitbucket (OAuth: repository)",
    "read the source": "read:repository:bitbucket (OAuth: repository)",
    "run the pipeline": "write:pipeline:bitbucket (OAuth: pipeline:write)",
    "stop the pipeline": "write:pipeline:bitbucket (OAuth: pipeline:write)",
}


def scope_message(action: str, error: ForbiddenError) -> str:
    refusal = f" Bitbucket says: {error.message}" if error.message else ""
    return f"Bitbucket refused to {action}: the credential needs {ACTION_SCOPES[action]}.{refusal}"


@contextmanager
def needing(action: str) -> Generator[None]:
    try:
        yield
    except ForbiddenError as error:
        raise CliError(scope_message(action, error), exit_code=ExitCode.FORBIDDEN) from error


__all__ = ["ACTION_SCOPES", "needing", "scope_message"]

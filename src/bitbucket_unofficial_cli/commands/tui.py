from typing import Final

import typer
from bitbucket import RetryPolicy

from bitbucket_unofficial_cli.runtime.context import get_app_context
from bitbucket_unofficial_cli.runtime.errors import CliError
from bitbucket_unofficial_cli.runtime.errors import handle_errors
from bitbucket_unofficial_cli.runtime.exit_codes import ExitCode
from bitbucket_unofficial_cli.services.inbox import load_inbox
from bitbucket_unofficial_cli.services.pr_threads import current_user

APP: Final = typer.Typer(help="Open the terminal interface (needs the `tui` extra).")
# A 429 with Retry-After comes back at once, so the app shows the wait instead of a silent sleep.
TUI_RETRY: Final = RetryPolicy(max_retry_after=0)
INSTALL_HINT: Final = (
    "Install it with `uv tool install 'bitbucket-unofficial-cli[tui]'` "
    "or `pip install 'bitbucket-unofficial-cli[tui]'`."
)


# A callback, not a command, so the command line is `bitbucket tui` with no verb.
@APP.callback(invoke_without_command=True)
@handle_errors
def tui(ctx: typer.Context) -> None:
    app_context = get_app_context(ctx)
    try:
        # Imported here so the plain CLI never needs Textual.
        from bitbucket_unofficial_cli.tui.app import InboxApp  # ruff: ignore[import-outside-top-level]  # pylint: disable=gajaguar-no-inline-imports
    except ModuleNotFoundError as error:
        if error.name != "textual":
            raise
        message = "`bitbucket tui` needs the optional extra `tui`."
        raise CliError(message, exit_code=ExitCode.CONFIGURATION, hint=INSTALL_HINT) from error
    workspace = app_context.workspace_slug()
    client = app_context.client(retry=TUI_RETRY)
    settings = app_context.services.settings.load().tui
    InboxApp(
        lambda notify: load_inbox(client, workspace, notify=notify),
        settings,
        workspace,
        # Inbox rows are keyed `workspace/slug`; the slug opens the repository.
        lambda full_name: client.workspace(workspace).repository(full_name.rpartition("/")[2]),
        lambda: current_user(client),
    ).run()

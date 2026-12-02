from __future__ import annotations

import asyncio
import sys
from typing import TYPE_CHECKING
from typing import Final

import httpx
import respx
from bitbucket import NO_RETRY
from bitbucket import BitbucketClient
from bitbucket import ClientOptions
from bitbucket.errors import RateLimitError
from textual.widgets import DataTable
from textual.widgets import Log
from textual.widgets import Static

from bitbucket_unofficial_cli.config.settings import TuiSettings
from bitbucket_unofficial_cli.runtime.exit_codes import ExitCode
from bitbucket_unofficial_cli.services.inbox import InboxRow
from bitbucket_unofficial_cli.tui.app import InboxApp
from tests.conftest import BASE_URL
from tests.conftest import USER_PAYLOAD
from tests.unit.commands.support import REPOS
from tests.unit.commands.support import page
from tests.unit.commands.support import run

if TYPE_CHECKING:
    from collections.abc import Callable

    import pytest
    from bitbucket.repository import RepositoryClient
    from textual.pilot import Pilot
    from typer import Typer
    from typer.testing import CliRunner

ROWS: Final = [
    InboxRow("acme/widgets", 1, "Fix it", "Ann", 1, 0, 0, "SUCCESSFUL", draft=False, needs_my_review=True),
    InboxRow("acme/gadgets", 2, "Add it", "Bob", 0, 3, 1, "FAILED", draft=True, needs_my_review=False),
]


def test_tui_without_the_extra_says_how_to_install_it(
    cli: Typer, runner: CliRunner, environ: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    monkeypatch.setitem(sys.modules, "textual", None)
    monkeypatch.delitem(sys.modules, "bitbucket_unofficial_cli.tui.app")
    # Act
    result = run(cli, runner, environ, "tui")
    # Assert
    assert result.exit_code == ExitCode.CONFIGURATION
    assert "needs the optional extra `tui`" in result.stderr
    assert "bitbucket-unofficial-cli[tui]" in result.stderr


@respx.mock
def test_tui_opens_the_inbox_of_the_workspace(
    cli: Typer, runner: CliRunner, environ: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    respx.get(f"{BASE_URL}/user").mock(return_value=httpx.Response(200, json=USER_PAYLOAD))
    respx.get("https://fake.bitbucket.test/internal/workspaces/acme/pullrequests").mock(return_value=page([]))
    opened: list[list[InboxRow]] = []
    monkeypatch.setattr(InboxApp, "run", lambda app: opened.append(app.loader(print)))
    # Act
    result = run(cli, runner, environ, "tui")
    # Assert
    assert result.exit_code == ExitCode.OK
    assert opened == [[]]


def _pilot(app: InboxApp, keys: list[str]) -> tuple[int, str]:
    async def drive() -> tuple[int, str]:
        async with app.run_test() as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause()
            await pilot.press(*keys)
            await pilot.pause()
            return app.query_one(DataTable).row_count, str(app.sub_title)

    return asyncio.run(drive())


def _app(loader: Callable[[Callable[[str], None]], list[InboxRow]]) -> InboxApp:
    return InboxApp(loader, TuiSettings(refresh_interval=0, refresh_key=False), "acme", _repository)


def _repository(full_name: str) -> RepositoryClient:
    client = BitbucketClient(access_token="tok", options=ClientOptions(base_url=BASE_URL, retry=NO_RETRY))
    return client.workspace("acme").repository(full_name.rpartition("/")[2])


def test_the_inbox_filters_with_keys_and_text() -> None:
    # Arrange
    app = _app(lambda notify: ROWS)
    # Act
    drafts_hidden = _pilot(app, ["d", "j", "k"])
    by_text = _pilot(_app(lambda notify: ROWS), ["slash", "g", "a", "d", "enter"])
    # Assert
    assert drafts_hidden == (1, "acme · 1 of 2 · exclude drafts")
    assert by_text == (1, "acme · 1 of 2")


def _rate_limited(notify: Callable[[str], None]) -> list[InboxRow]:
    raise RateLimitError(429, retry_after=9999)


def test_a_rate_limit_shows_the_capped_wait() -> None:
    # Arrange
    app = _app(_rate_limited)
    notes: list[str] = []
    app.notify = lambda message, **options: notes.append(message)  # type: ignore[method-assign]
    # Act
    rows, _ = _pilot(app, [])
    # Assert
    assert rows == 0
    assert notes == ["Bitbucket rate limit reached; retrying in 300 s."]


async def _settle(app: InboxApp, pilot: Pilot[None]) -> None:
    for _ in range(3):
        await app.workers.wait_for_complete()
        await pilot.pause()


async def _open_and_act(app: InboxApp) -> tuple[str, list[str]]:
    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await pilot.press("enter")
        await _settle(app, pilot)
        detail = str(app.screen.query_one("#detail", Static).render())
        await pilot.press("a")
        await _settle(app, pilot)
        await pilot.press("m", *"go", "enter")
        await _settle(app, pilot)
        await pilot.press("enter")
        await _settle(app, pilot)
        await pilot.press("enter")
        await _settle(app, pilot)
        return detail, list(app.screen.query_one(Log).lines)


@respx.mock
def test_a_pull_request_opens_its_detail_actions_and_step_log() -> None:
    # Arrange
    prs = f"{REPOS}/gadgets/pullrequests/2"
    pipelines = f"{REPOS}/gadgets/pipelines"
    pull_request = {"id": 2, "title": "Add it", "state": "OPEN", "source": {"branch": {"name": "add"}}}
    respx.get(prs).mock(return_value=httpx.Response(200, json=pull_request))
    respx.get(f"{prs}/mergeability/checks").mock(return_value=page([]))
    approve = respx.post(f"{prs}/approve").mock(return_value=httpx.Response(200, json={}))
    merge = respx.post(f"{prs}/merge").mock(return_value=httpx.Response(200, json=pull_request))
    respx.get(pipelines).mock(return_value=page([{"uuid": "{p1}", "build_number": 3}]))
    respx.get(f"{pipelines}/{{p1}}/steps").mock(return_value=page([{"uuid": "{s1}", "name": "Test"}]))
    respx.get(f"{pipelines}/{{p1}}/steps/{{s1}}/log").mock(return_value=httpx.Response(200, content=b"boom"))
    app = _app(lambda notify: ROWS[1:])
    notes: list[str] = []
    app.notify = lambda message, **options: notes.append(message)  # type: ignore[method-assign]
    # Act
    detail, log = asyncio.run(_open_and_act(app))
    # Assert
    assert "Add it" in detail
    assert approve.called
    assert merge.called
    assert notes == [
        "Done: approve the pull request.",
        "Merging; waiting for Bitbucket to finish.",
        "Merged pull request 2.",
    ]
    assert log == ["boom"]

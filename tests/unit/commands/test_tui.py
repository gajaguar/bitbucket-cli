from __future__ import annotations

import asyncio
import io
import json
import sys
import threading
from dataclasses import replace
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import TYPE_CHECKING
from typing import Final

import httpx
import pytest
import respx
from bitbucket import NO_RETRY
from bitbucket import BitbucketClient
from bitbucket import ClientOptions
from bitbucket.errors import RateLimitError
from rich.console import Console
from rich.text import Text
from textual import events
from textual.widgets import ContentSwitcher
from textual.widgets import DataTable
from textual.widgets import Log
from textual.widgets import OptionList
from textual.widgets import Static
from textual.widgets.data_table import RowKey

from bitbucket_unofficial_cli.config.settings import TuiSettings
from bitbucket_unofficial_cli.runtime.exit_codes import ExitCode
from bitbucket_unofficial_cli.services.inbox import InboxRow
from bitbucket_unofficial_cli.tui import preview
from bitbucket_unofficial_cli.tui.app import InboxApp
from bitbucket_unofficial_cli.tui.detail import TextScreen
from bitbucket_unofficial_cli.tui.keys import HelpScreen
from bitbucket_unofficial_cli.tui.keys import WhichKey
from bitbucket_unofficial_cli.tui.keys import entries
from bitbucket_unofficial_cli.tui.preview import FULLSCREEN
from bitbucket_unofficial_cli.tui.preview import PreviewPanel
from bitbucket_unofficial_cli.tui.preview import ReviewArea
from bitbucket_unofficial_cli.tui.sections import HEADER
from bitbucket_unofficial_cli.tui.sections import age
from bitbucket_unofficial_cli.tui.sections import ci_mark
from bitbucket_unofficial_cli.tui.sections import header
from bitbucket_unofficial_cli.tui.sections import initials
from bitbucket_unofficial_cli.tui.sections import jump
from bitbucket_unofficial_cli.tui.sections import reviewers
from bitbucket_unofficial_cli.tui.tabs import TabTable
from tests.conftest import BASE_URL
from tests.conftest import USER_PAYLOAD
from tests.unit.commands.support import REPOS
from tests.unit.commands.support import page
from tests.unit.commands.support import run

if TYPE_CHECKING:
    from collections.abc import Callable

    from bitbucket.workspace import WorkspaceClient
    from textual.pilot import Pilot
    from typer import Typer
    from typer.testing import CliRunner

ME: Final = "{me}"
ROWS: Final = [
    InboxRow("acme/widgets", 1, "Fix it", "Ann", 1, 0, 0, "SUCCESSFUL", draft=False, needs_my_review=True),
    InboxRow("acme/gadgets", 2, "Add it", "Bob", 0, 3, 1, "FAILED", draft=True, needs_my_review=False),
]
BRANCHED: Final = [
    replace(ROWS[0], source="feat/x", destination="main", reviewers=("Ann", "Bob")),
    replace(ROWS[1], id=3, source="fix/y", destination="dev"),
]
MOVED: Final = "The list changed; move the cursor to pick a pull request."


@pytest.fixture(autouse=True)  # ruff: ignore[pytest-fixture-autouse]  every test must not hit Bitbucket for the preview
def _slow_preview(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preview, "PREVIEW_DELAY", 3600.0)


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
    return InboxApp(
        loader,
        TuiSettings(refresh_interval=0, refresh_key=False),
        _workspace(),
        lambda: ME,
    )


def _workspace() -> WorkspaceClient:
    client = BitbucketClient(access_token="tok", options=ClientOptions(base_url=BASE_URL, retry=NO_RETRY))
    return client.workspace("acme")


def test_the_inbox_filters_with_keys_and_text() -> None:
    # Arrange
    app = _app(lambda notify: ROWS)
    # Act
    drafts_hidden = _pilot(app, ["space", "f", "d", "j", "k"])
    by_text = _pilot(_app(lambda notify: ROWS), ["slash", "g", "a", "d", "enter"])
    # Assert
    assert drafts_hidden == (4, "acme · 1 of 2 · exclude drafts")
    assert by_text == (4, "acme · 1 of 2")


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
        detail = _preview(app)
        await pilot.press("a")
        await _settle(app, pilot)
        await pilot.press("m", "enter")
        await _settle(app, pilot)
        await pilot.press("]", "]", "]", "3", "enter")
        await _settle(app, pilot)
        await pilot.press("enter")
        await _settle(app, pilot)
        return detail, list(app.screen.query_one(Log).lines)


@respx.mock
def test_a_pull_request_opens_its_detail_actions_and_step_log(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    monkeypatch.setattr(preview, "PREVIEW_DELAY", 0)
    prs = f"{REPOS}/gadgets/pullrequests/2"
    pipelines = f"{REPOS}/gadgets/pipelines"
    pull_request = {"id": 2, "title": "Add it", "state": "OPEN", "source": {"branch": {"name": "add"}}}
    respx.get(prs).mock(return_value=httpx.Response(200, json=pull_request))
    respx.get(f"{prs}/mergeability/checks").mock(return_value=page([]))
    respx.get(f"{prs}/comments").mock(return_value=page([]))
    respx.get(f"{prs}/tasks").mock(return_value=page([]))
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


async def _threads(app: InboxApp) -> list[tuple[int, bool, bool]]:
    seen = []
    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await pilot.press("]", "3")
        await _settle(app, pilot)
        table = app.query_one("#threads", DataTable)
        for keys in (["enter"], ["j"], ["s"]):
            await pilot.press(*keys)
            await _settle(app, pilot)
            seen.append((
                table.row_count,
                table.check_action("edit", ()) is True,
                table.check_action("delete", ()) is True,
            ))
        await pilot.press("n", *"hi", "enter")
        await _settle(app, pilot)
    return seen


@respx.mock
def test_threads_expand_offer_edit_on_mine_only_and_act(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    monkeypatch.setattr(preview, "PREVIEW_DELAY", 0)
    prs = f"{REPOS}/gadgets/pullrequests/2"
    respx.get(prs).mock(return_value=httpx.Response(200, json={"id": 2, "source": {"branch": {"name": "add"}}}))
    respx.get(f"{prs}/mergeability/checks").mock(return_value=page([]))
    respx.get(f"{REPOS}/gadgets/pipelines").mock(return_value=page([]))
    comments = [
        {"id": 1, "content": {"raw": "Why?"}, "user": {"uuid": "{ann}", "display_name": "Ann"}},
        {"id": 2, "content": {"raw": "So"}, "user": {"uuid": ME, "display_name": "Me"}, "parent": {"id": 1}},
    ]
    respx.get(f"{prs}/comments").mock(return_value=page(comments))
    resolve = respx.post(f"{prs}/comments/2/resolve").mock(return_value=httpx.Response(200, json={"id": 2}))
    resolve_root = respx.post(f"{prs}/comments/1/resolve").mock(return_value=httpx.Response(200, json={"id": 1}))
    create = respx.post(f"{prs}/comments").mock(return_value=httpx.Response(201, json={"id": 3}))
    app = _app(lambda notify: ROWS[1:])
    notes: list[str] = []
    app.notify = lambda message, **options: notes.append(message)  # type: ignore[method-assign]
    # Act
    seen = asyncio.run(_threads(app))
    # Assert
    assert seen == [(2, False, False), (2, True, True), (2, True, True)]
    assert resolve_root.called
    assert not resolve.called
    assert json.loads(create.calls.last.request.content) == {"content": {"raw": "hi"}}
    assert notes == ["Thread resolved.", "Thread added."]


async def _run_custom(app: InboxApp) -> list[str]:
    async with app.run_test() as pilot:
        await _settle(app, pilot)
        for keys in (["p"], ["enter"], ["enter"], ["enter"], ["ctrl+s"], [*"nope", "enter"]):
            await pilot.press(*keys)
            await _settle(app, pilot)
        for keys in (["enter"], ["ctrl+s"], [*"deploy", "enter"], ["s"]):
            await pilot.press(*keys)
            await _settle(app, pilot)
        return [str(app.screen.query_one(DataTable).get_row_at(0)[0])]


async def _escape_pushed(app: InboxApp) -> tuple[int, int, int]:
    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await pilot.press("escape")
        base = len(app.screen_stack)
        await pilot.press("p")
        await _settle(app, pilot)
        pushed = len(app.screen_stack)
        await pilot.press("escape")
        await _settle(app, pilot)
        return base, pushed, len(app.screen_stack)


@respx.mock
def test_escape_closes_a_pushed_screen_but_never_the_base_screen() -> None:
    # Arrange
    respx.get(REPOS).mock(return_value=page([{"full_name": "acme/widgets"}]))
    app = _app(lambda notify: [])
    # Act
    base, pushed, after = asyncio.run(_escape_pushed(app))
    # Assert
    assert (base, pushed, after) == (1, 2, 1)


@respx.mock
def test_a_custom_pipeline_runs_only_after_its_name_is_typed() -> None:
    # Arrange
    widgets = f"{REPOS}/widgets"
    respx.get(REPOS).mock(return_value=page([{"full_name": "acme/widgets"}]))
    yml = b"pipelines:\n  custom:\n    deploy:\n      - variables:\n          - name: ENV\n            default: dev\n"
    respx.get(f"{widgets}/refs/branches").mock(return_value=page([{"name": "main"}]))
    respx.get(f"{widgets}/src/main/bitbucket-pipelines.yml").mock(return_value=httpx.Response(200, content=yml))
    create = respx.post(f"{widgets}/pipelines").mock(
        return_value=httpx.Response(201, json={"uuid": "{p1}", "build_number": 5})
    )
    respx.get(f"{widgets}/pipelines/{{p1}}/steps").mock(return_value=page([{"uuid": "{s1}", "name": "Deploy"}]))
    stop = respx.post(f"{widgets}/pipelines/{{p1}}/stopPipeline").mock(return_value=httpx.Response(204))
    app = _app(lambda notify: [])
    notes: list[str] = []
    app.notify = lambda message, **options: notes.append(message)  # type: ignore[method-assign]
    # Act
    steps = asyncio.run(_run_custom(app))
    # Assert
    assert create.call_count == 1
    assert json.loads(create.calls.last.request.content)["variables"] == [{"key": "ENV", "value": "dev"}]
    assert stop.called
    assert steps == ["Deploy"]
    assert notes == [
        "The name typed does not match 'deploy'; the pipeline was not started.",
        "Started pipeline 5.",
        "Stop requested.",
    ]


async def _steps[T](app: InboxApp, read: Callable[[InboxApp], T], *keys: str) -> list[T]:
    async with app.run_test() as pilot:
        await _settle(app, pilot)
        seen = [read(app)]
        for key in keys:
            await pilot.press(key)
            await _settle(app, pilot)
            seen.append(read(app))
        return seen


def _panel(app: InboxApp) -> int:
    panels = [node for node in app.screen_stack[0].focused.ancestors_with_self if node.has_class("panel")]
    return int(str(panels[0].id).removeprefix("panel-"))


def _status_line(app: InboxApp) -> tuple[str, str]:
    return str(app.query_one("#status-panel", Static).render()), str(app.query_one("#status", Static).render())


def _preview(app: InboxApp) -> str:
    return str(app.query_one("#preview", Static).render())


def _filter(app: InboxApp) -> tuple[str, int]:
    return app.filters.text, _panel(app)


def _borders(app: InboxApp) -> list[bool]:
    return [app.query_one(f"#panel-{number}").has_focus_within for number in (2, 3)]


def _screens(app: InboxApp) -> tuple[int, int]:
    return len(app.screen_stack), _panel(app)


@pytest.mark.parametrize("number", [1, 2, 3, 4])
def test_a_digit_focuses_its_panel(number: int) -> None:
    # Arrange
    app = _app(lambda notify: ROWS)
    # Act
    panels = asyncio.run(_steps(app, _panel, str(number)))
    # Assert
    assert panels == [2, number]


@pytest.mark.parametrize(("forward", "backward"), [("l", "h"), ("tab", "shift+tab")])
def test_l_and_h_cycle_the_panels_like_tab(forward: str, backward: str) -> None:
    # Arrange
    app = _app(lambda notify: ROWS)
    # Act
    panels = asyncio.run(_steps(app, _panel, forward, forward, forward, forward, backward, backward))
    # Assert
    assert panels == [2, 3, 4, 1, 2, 1, 4]


def test_the_focused_panel_has_the_focus_border() -> None:
    # Arrange
    app = _app(lambda notify: ROWS)
    # Act
    borders = asyncio.run(_steps(app, _borders, "3"))
    # Assert
    assert borders == [[True, False], [False, True]]


def test_the_status_line_names_the_panel_and_the_filter() -> None:
    # Arrange
    app = _app(lambda notify: ROWS)
    # Act
    status = asyncio.run(_steps(app, _status_line, "3", "slash", "g"))
    # Assert
    assert status == [
        ("LIST", "For you"),
        ("PREVIEW", "For you │ ⟲ 2/2"),
        ("LIST", "For you │ ⟲ 2/2 │ /"),
        ("LIST", "For you │ ⟲ 2/2 │ /g 1/2"),
    ]


def test_the_preview_shows_the_highlighted_row() -> None:
    # Arrange
    app = _app(lambda notify: BRANCHED)
    # Act
    first, second = asyncio.run(_steps(app, _preview, "j"))
    # Assert
    assert "Fix it #1\nfeat/x -> main\n" in first
    assert "Reviewers: Ann, Bob" in first
    assert "Add it #3\nfix/y -> dev\n" in second
    assert "Reviewers: none" in second


def test_recent_repos_list_each_repository_once() -> None:
    # Arrange
    app = _app(lambda notify: [*ROWS, replace(ROWS[1], id=3)])
    # Act
    counts = asyncio.run(_steps(app, lambda app: app.query_one("#repos", OptionList).option_count))
    # Assert
    assert counts == [2]


def test_the_search_mode_types_the_navigation_keys() -> None:
    # Arrange
    app = _app(lambda notify: ROWS)
    # Act
    typed = asyncio.run(_steps(app, _filter, "3", "slash", "h", "l", "2", "j", "k"))
    # Assert
    assert typed == [("", 2), ("", 3), ("", 2), ("h", 2), ("hl", 2), ("hl2", 2), ("hl2j", 2), ("hl2jk", 2)]


@respx.mock
def test_the_inbox_keys_stay_on_the_inbox_under_a_pushed_screen(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    monkeypatch.setattr(preview, "PREVIEW_DELAY", 0)
    prs = f"{REPOS}/gadgets/pullrequests/2"
    respx.get(prs).mock(return_value=httpx.Response(200, json={"id": 2, "source": {"branch": {"name": "add"}}}))
    respx.get(f"{prs}/mergeability/checks").mock(return_value=page([]))
    pipelines = f"{REPOS}/gadgets/pipelines"
    respx.get(pipelines).mock(return_value=page([{"uuid": "{p1}"}]))
    respx.get(f"{pipelines}/{{p1}}/steps").mock(return_value=page([{"uuid": "{s1}", "name": "Test"}]))
    respx.get(f"{pipelines}/{{p1}}/steps/{{s1}}/log").mock(return_value=httpx.Response(200, content=b"boom"))
    respx.get(f"{prs}/comments").mock(return_value=page([]))
    respx.get(f"{prs}/tasks").mock(return_value=page([]))
    app = _app(lambda notify: ROWS[1:])
    # Act
    seen = asyncio.run(_pressed(app, _screens, "]", "]", "]", "3", "enter", "1", "tab"))
    # Assert
    assert seen == [(1, 2), (1, 2), (1, 2), (1, 3), (2, 3), (2, 3), (2, 3)]


@pytest.mark.parametrize(
    ("updated", "expected"),
    [
        (None, ""),
        (timedelta(seconds=59), "0m"),
        (timedelta(minutes=59), "59m"),
        (timedelta(hours=23), "23h"),
        (timedelta(days=29), "29d"),
        (timedelta(days=61), "2mo"),
    ],
)
def test_the_age_uses_the_largest_unit_below_its_limit(updated: timedelta | None, expected: str) -> None:
    # Arrange
    now = datetime(2026, 12, 15, tzinfo=UTC)
    # Act
    shown = age(None if updated is None else now - updated, now)
    # Assert
    assert shown == expected


@pytest.mark.parametrize(("name", "expected"), [("Ann Lee", "AL"), ("bob", "BO"), ("Ann Marie Lee", "AM")])
def test_initials_take_two_letters_of_a_name(name: str, expected: str) -> None:
    # Arrange
    # Act
    letters = initials(name)
    # Assert
    assert letters == expected


def test_reviewers_show_initials_marked_by_their_review() -> None:
    # Arrange
    row = replace(
        ROWS[0], reviewers=("Ann Lee", "Bob", "Cy Day"), reviewer_states=("approved", "changes_requested", "")
    )
    # Act
    shown = reviewers(row)
    # Assert
    assert shown == "✓AL ~BO CD"


@pytest.mark.parametrize(
    ("build", "expected"),
    [("SUCCESSFUL", "✓"), ("FAILED", "✗"), ("INPROGRESS", "…"), ("STOPPED", "■"), ("", "·")],
)
def test_the_ci_mark_shows_the_build_state(build: str, expected: str) -> None:
    # Arrange
    # Act
    mark = ci_mark(build)
    # Assert
    assert mark == expected


@pytest.mark.parametrize(("folded", "expected"), [(False, "▾ TO REVIEW · 4"), (True, "▸ TO REVIEW · 4")])
def test_a_section_header_shows_its_fold_and_count(*, folded: bool, expected: str) -> None:
    # Arrange
    # Act
    text = header("review", 4, folded=folded)
    # Assert
    assert text == expected


@pytest.mark.parametrize(("current", "direction", "expected"), [(1, 1, 3), (3, 1, 1), (2, -1, 1), (1, -1, 3)])
def test_a_match_jump_skips_headers_and_wraps(current: int, direction: int, expected: int) -> None:
    # Arrange
    keys = ["section:review", "acme/a#1", "section:yours", "acme/a#2"]
    # Act
    index = jump(keys, current, direction)
    # Assert
    assert index == expected


REVIEW_TITLES: Final = (
    "Review one",
    "Review two",
    "Review three",
    "Retry transient failures",
    "Review five",
    "Review six",
)
PILOT_ROWS: Final = [
    *(
        replace(ROWS[0], repository="acme/widgets", id=number, title=title, draft=number == 12)
        for number, title in zip(range(11, 17), REVIEW_TITLES, strict=True)
    ),
    replace(ROWS[0], repository="acme/widgets", id=21, title="Mine one", mine=True),
    replace(ROWS[0], repository="acme/widgets", id=22, title="Mine two", mine=True),
    replace(ROWS[0], repository="acme/widgets", id=31, title="Closed one", state="MERGED"),
    replace(ROWS[0], repository="acme/widgets", id=32, title="Closed two", state="MERGED"),
]


def _cursor(app: InboxApp) -> str:
    return app.keys[app.screen_stack[0].query_one("#inbox", DataTable).cursor_row]


def _rows(app: InboxApp) -> tuple[str, int]:
    return _cursor(app), len(app.keys)


def _search_state(app: InboxApp) -> tuple[bool, int, str, str]:
    return app.typing, _panel(app), _cursor(app), app.filters.text


def _draft_filter(app: InboxApp) -> tuple[bool, int]:
    return app.filters.exclude_drafts, len(app.keys)


def _detail(app: InboxApp) -> tuple[bool, str]:
    return app.screen_stack[0].has_class(FULLSCREEN), _preview(app)


async def _until(app: InboxApp, pilot: Pilot[None], done: Callable[[], bool]) -> None:
    for _ in range(500):
        await app.workers.wait_for_complete()
        await pilot.pause()
        if done():
            return
        await asyncio.sleep(0.01)
    raise TimeoutError


async def _pressed[T](app: InboxApp, read: Callable[[InboxApp], T], *sequences: str) -> list[T]:
    async with app.run_test() as pilot:
        await _settle(app, pilot)
        seen = []
        for sequence in sequences:
            await pilot.press(*sequence.split())
            await _settle(app, pilot)
            seen.append(read(app))
        return seen


def test_slash_from_a_row_opens_the_search_and_escape_returns_to_that_row() -> None:
    # Arrange
    app = _app(lambda notify: PILOT_ROWS)
    # Act
    seen = asyncio.run(_pressed(app, _search_state, "j j j j", "slash", "escape"))
    # Assert
    row = "acme/widgets#15"
    assert seen == [(False, 2, row, ""), (True, 2, row, ""), (False, 2, row, "")]


def test_enter_keeps_the_search_text_and_lands_on_the_first_match_when_the_origin_row_is_gone() -> None:
    # Arrange
    app = _app(lambda notify: PILOT_ROWS)
    # Act
    seen = asyncio.run(_pressed(app, _search_state, "j j j j", "slash", "r e t r y", "enter"))
    # Assert
    assert seen == [
        (False, 2, "acme/widgets#15", ""),
        (True, 2, "acme/widgets#15", ""),
        (True, 2, "acme/widgets#14", "retry"),
        (False, 2, "acme/widgets#14", "retry"),
    ]


def test_n_and_n_move_between_the_matches_and_wrap() -> None:
    # Arrange
    app = _app(lambda notify: PILOT_ROWS)
    # Act
    seen = asyncio.run(_pressed(app, _cursor, "slash", "r e v i e w", "enter", "n", "n", "n", "n", "n", "N"))
    # Assert
    rows = [f"acme/widgets#{number}" for number in (11, 12, 13, 15, 16)]
    assert seen == [rows[0], rows[0], rows[0], *rows[1:], rows[0], rows[-1]]


def test_n_without_search_text_does_nothing() -> None:
    # Arrange
    app = _app(lambda notify: PILOT_ROWS)
    # Act
    seen = asyncio.run(_pressed(app, _cursor, "n", "N"))
    # Assert
    assert seen == ["acme/widgets#11"] * 2


def test_za_folds_and_unfolds_the_section_under_the_cursor() -> None:
    # Arrange
    app = _app(lambda notify: PILOT_ROWS)
    # Act
    seen = asyncio.run(_pressed(app, _rows, "z a", "z a"))
    # Assert
    assert seen == [("section:review", 5), ("section:review", 11)]


def test_za_on_the_closed_header_shows_its_rows() -> None:
    # Arrange
    app = _app(lambda notify: PILOT_ROWS)
    # Act
    seen = asyncio.run(_pressed(app, _rows, "j j j j j j j j j", "z a", "j"))
    # Assert
    assert seen == [("section:closed", 11), ("section:closed", 13), ("acme/widgets#31", 13)]


def _titled(titles: dict[int, str]) -> Callable[[httpx.Request], httpx.Response]:
    def detail(request: httpx.Request) -> httpx.Response:
        number = int(request.url.path.rsplit("/", 1)[1])
        pull_request = {
            "id": number,
            "title": titles.get(number, ""),
            "state": "OPEN",
            "source": {"branch": {"name": "add"}},
        }
        return httpx.Response(200, json=pull_request)

    return detail


@respx.mock
def test_enter_opens_the_detail_of_a_row_of_each_section(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    monkeypatch.setattr(preview, "PREVIEW_DELAY", 0)
    titles = {11: "Review one", 21: "Mine one", 31: "Closed one"}
    respx.get(url__regex=r"/pullrequests/\d+$").mock(side_effect=_titled(titles))
    respx.get(url__regex=r"/mergeability/checks$").mock(return_value=page([]))
    respx.get(f"{REPOS}/widgets/pipelines").mock(return_value=page([]))
    paths = {11: "", 21: "j j j j j j j", 31: "j j j j j j j j j z a j"}
    # Act
    opened = {
        number: asyncio.run(_pressed(_app(lambda notify: PILOT_ROWS), _detail, f"{path} enter".strip()))[-1]
        for number, path in paths.items()
    }
    # Assert
    assert [full for full, _text in opened.values()] == [True, True, True]
    assert all(titles[number] in text for number, (_full, text) in opened.items())


def test_slash_from_another_panel_focuses_the_inbox_and_types() -> None:
    # Arrange
    app = _app(lambda notify: PILOT_ROWS)
    # Act
    seen = asyncio.run(_pressed(app, _search_state, "3", "slash"))
    # Assert
    assert seen == [(False, 3, "acme/widgets#11", ""), (True, 2, "acme/widgets#11", "")]


def test_space_f_d_excludes_drafts_and_a_bare_d_does_nothing() -> None:
    # Arrange
    app = _app(lambda notify: PILOT_ROWS)
    # Act
    seen = asyncio.run(_pressed(app, _draft_filter, "space f", "d", "d"))
    # Assert
    assert seen == [(False, 11), (True, 10), (True, 10)]


def _menu(app: InboxApp) -> tuple[bool, bool, str]:
    base = app.screen_stack[0]
    return base.query_one(WhichKey).display, base.has_class(FULLSCREEN), _cursor(app)


def test_space_opens_the_menu_and_escape_or_another_key_only_closes_it() -> None:
    # Arrange
    app = _app(lambda notify: PILOT_ROWS)
    # Act
    seen = asyncio.run(_pressed(app, _menu, "space", "escape", "space", "j", "enter", "space", "escape"))
    # Assert
    row = "acme/widgets#11"
    assert seen == [
        (True, False, row),
        (False, False, row),
        (True, False, row),
        (False, False, row),
        (False, True, row),
        (True, True, row),
        (False, True, row),
    ]


def test_a_control_key_still_quits_during_a_search() -> None:
    # Arrange
    app = _app(lambda notify: PILOT_ROWS)
    # Act
    seen = asyncio.run(_pressed(app, lambda app: (app.typing, app._exit), "slash", "ctrl+q"))  # ruff: ignore[private-member-access]
    # Assert
    assert seen == [(True, False), (True, True)]


async def _click_away(app: InboxApp, target: str) -> tuple[bool, int, str]:
    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await pilot.press("slash", "r")
        await _settle(app, pilot)
        await pilot.click(target)
        await _settle(app, pilot)
        await pilot.press("j")
        await _settle(app, pilot)
        return app.typing, _panel(app), app.filters.text


def test_a_click_on_another_panel_ends_the_search_and_keeps_the_text() -> None:
    # Arrange
    app = _app(lambda notify: PILOT_ROWS)
    # Act
    seen = asyncio.run(_click_away(app, "#repos"))
    # Assert
    assert seen == (False, 4, "r")


def _notes(app: InboxApp) -> list[str]:
    notes: list[str] = []
    app.notify = lambda message, **options: notes.append(message)  # type: ignore[method-assign]
    return notes


def _tabs(app: InboxApp) -> tuple[str, tuple[str, ...], int]:
    title = Text.from_markup(str(app.query_one("#panel-3").border_title))
    bold = tuple(title.plain[span.start : span.end] for span in title.spans if str(span.style) == "bold")
    return app.query_one("#tabs", ContentSwitcher).current, bold, _panel(app)


def test_the_brackets_switch_the_tab_of_the_preview_and_keep_the_focus_in_the_list() -> None:
    # Arrange
    app = _app(lambda notify: PILOT_ROWS)
    # Act
    seen = asyncio.run(_pressed(app, _tabs, "]", "]", "["))
    # Assert
    assert seen == [("threads", ("Threads",), 2), ("tasks", ("Tasks",), 2), ("threads", ("Threads",), 2)]


def test_a_digit_then_a_bracket_focuses_the_tab_table() -> None:
    # Arrange
    app = _app(lambda notify: PILOT_ROWS)
    # Act
    focused = asyncio.run(_pressed(app, lambda app: app.focused.id, "3", "]"))
    # Assert
    assert focused == ["summary", "threads"]


def _layout(app: InboxApp) -> tuple[bool, bool, int, str, str, str]:
    return (
        app.query_one("#left").display,
        app.query_one("#panel-2").display,
        _panel(app),
        app.focused.id,
        _cursor(app),
        app.filters.text,
    )


def test_enter_shows_the_row_full_screen_and_escape_restores_the_list_and_its_search() -> None:
    # Arrange
    app = _app(lambda notify: PILOT_ROWS)
    # Act
    seen = asyncio.run(_pressed(app, _layout, "slash r e t r y enter", "enter", "escape"))
    # Assert
    assert seen == [
        (True, True, 2, "inbox", "acme/widgets#14", "retry"),
        (False, False, 3, "summary", "acme/widgets#14", "retry"),
        (True, True, 2, "inbox", "acme/widgets#14", "retry"),
    ]


@respx.mock
def test_a_approves_the_pull_request_under_the_cursor_and_nothing_on_a_header_or_a_closed_row() -> None:
    # Arrange
    approvals = {
        route: respx.post(f"{REPOS}/{route}/approve").mock(return_value=httpx.Response(200, json={}))
        for route in ("widgets/pullrequests/1", "gadgets/pullrequests/2", "widgets/pullrequests/31")
    }
    respx.get(f"{REPOS}/gadgets/pullrequests/2").mock(return_value=httpx.Response(200, json={"id": 2}))
    respx.get(f"{REPOS}/gadgets/pullrequests/2/mergeability/checks").mock(return_value=page([]))
    apps = [
        _app(lambda notify: ROWS),
        _app(lambda notify: PILOT_ROWS),
        _app(lambda notify: [replace(ROWS[0], id=31, state="MERGED")]),
    ]
    notes = [_notes(app) for app in apps]
    # Act
    paths = [["j", "a"], [*["j"] * 6, "a"], ["j", "j", "z a", "j", "a"]]
    seen = [asyncio.run(_pressed(app, _cursor, *path))[-1] for app, path in zip(apps, paths, strict=True)]
    # Assert
    assert seen == ["acme/gadgets#2", "section:yours", "acme/widgets#31"]
    assert [route.called for route in approvals.values()] == [False, True, False]
    assert notes == [["Done: approve the pull request."], [], []]


async def _move_and_approve(app: InboxApp, row: int) -> None:
    async with app.run_test(size=(120, 40)) as pilot:
        await _until(app, pilot, lambda: bool(app.keys))
        inbox = app.screen_stack[0].query_one("#inbox", DataTable)
        inbox.move_cursor(row=1)
        await pilot.pause()
        # No pause between the two: the key is handled before the RowHighlighted of the move.
        inbox.move_cursor(row=row)
        app.query_one(ReviewArea).action_review("approve the pull request")
        await app.workers.wait_for_complete()
        await pilot.pause()


@respx.mock
@pytest.mark.parametrize(("row", "expected"), [(2, [False, True]), (7, [False, False])], ids=["row", "header"])
def test_a_review_key_queued_behind_a_cursor_move_uses_the_row_under_the_cursor(
    row: int, expected: list[bool]
) -> None:
    # Arrange
    approvals = [
        respx.post(f"{REPOS}/widgets/pullrequests/{number}/approve").mock(return_value=httpx.Response(200, json={}))
        for number in (11, 12)
    ]
    respx.get(f"{REPOS}/widgets/pullrequests/12").mock(return_value=httpx.Response(200, json={"id": 12}))
    respx.get(f"{REPOS}/widgets/pullrequests/12/mergeability/checks").mock(return_value=page([]))
    # Act
    asyncio.run(_move_and_approve(_app(lambda notify: PILOT_ROWS), row))
    # Assert
    assert [route.called for route in approvals] == expected


async def _around_reload[T](app: InboxApp, rows: list[InboxRow], read: Callable[[InboxApp], T], *keys: str) -> list[T]:
    async with app.run_test() as pilot:
        await _settle(app, pilot)
        seen = []
        for index, sequence in enumerate(keys):
            if index == 1:
                rows[:] = rows[1:]
                app.load()
                await _settle(app, pilot)
            await pilot.press(*sequence.split())
            await _settle(app, pilot)
            seen.append(read(app))
        return seen


@respx.mock
def test_the_merge_modal_merges_the_pull_request_it_was_opened_on() -> None:
    # Arrange
    merged = {"id": 1, "title": "Fix it", "state": "OPEN", "source": {"branch": {"name": "fix"}}}
    merges = {
        route: respx.post(f"{REPOS}/{route}/merge").mock(return_value=httpx.Response(200, json=merged))
        for route in ("widgets/pullrequests/1", "gadgets/pullrequests/2")
    }
    rows = [*ROWS]
    app = _app(lambda notify: list(rows))
    notes = _notes(app)
    # Act
    seen = asyncio.run(_around_reload(app, rows, lambda app: (len(app.screen_stack), _cursor(app)), "m", "enter"))
    # Assert
    assert seen == [(2, "acme/widgets#1"), (1, "acme/gadgets#2")]
    assert [route.called for route in merges.values()] == [True, False]
    assert notes == ["Merging; waiting for Bitbucket to finish.", "Merged pull request 1."]


@respx.mock
def test_a_review_key_on_a_row_a_refresh_moved_the_cursor_to_asks_to_pick_again() -> None:
    # Arrange
    approvals = [
        respx.post(f"{REPOS}/widgets/pullrequests/{number}/approve").mock(return_value=httpx.Response(200, json={}))
        for number in (2, 3)
    ]
    respx.get(f"{REPOS}/widgets/pullrequests/3").mock(return_value=httpx.Response(200, json={"id": 3}))
    respx.get(f"{REPOS}/widgets/pullrequests/3/mergeability/checks").mock(return_value=page([]))
    rows = [replace(ROWS[0], id=number) for number in (1, 2, 3)]
    app = _app(lambda notify: list(rows))
    notes = _notes(app)
    # Act
    seen = asyncio.run(_around_reload(app, rows, _cursor, "", "a", "j a"))
    # Assert
    assert seen == ["acme/widgets#1", "acme/widgets#2", "acme/widgets#3"]
    assert [route.called for route in approvals] == [False, True]
    assert notes == [MOVED, "Done: approve the pull request."]


def _history_mocks(approved: int) -> list[respx.Route]:
    respx.get(f"{REPOS}/widgets/pullrequests/{approved}").mock(return_value=httpx.Response(200, json={"id": approved}))
    respx.get(f"{REPOS}/widgets/pullrequests/{approved}/mergeability/checks").mock(return_value=page([]))
    return [
        respx.post(f"{REPOS}/widgets/pullrequests/{number}/approve").mock(return_value=httpx.Response(200, json={}))
        for number in (1, 2, 3)
    ]


def _view_state(app: InboxApp) -> tuple[bool, str | None, str]:
    base = app.screen_stack[0]
    return base.has_class(FULLSCREEN), base.query_one(PreviewPanel).key, _status_line(app)[1]


@respx.mock
def test_history_back_to_a_full_screen_view_approves_its_pull_request_and_records_no_restore() -> None:
    # Arrange
    approvals = _history_mocks(1)
    app = _app(lambda notify: [replace(ROWS[0], id=number) for number in (1, 2, 3)])
    notes = _notes(app)
    # Act
    seen = asyncio.run(_pressed(app, _view_state, "enter", "escape", "j", "ctrl+o", "a", "ctrl+n", "ctrl+o"))
    # Assert
    first, second = "acme/widgets#1", "acme/widgets#2"
    assert seen == [
        (True, first, "For you │ ⟲ 2/2"),
        (False, first, "For you │ ⟲ 3/3"),
        (False, second, "For you │ ⟲ 3/3"),
        (True, first, "For you │ ⟲ 2/3"),
        (True, first, "For you │ ⟲ 2/3"),
        (False, second, "For you │ ⟲ 3/3"),
        (True, first, "For you │ ⟲ 2/3"),
    ]
    assert [route.called for route in approvals] == [True, False, False]
    assert notes == ["Done: approve the pull request."]


@respx.mock
def test_history_to_a_pull_request_a_refresh_removed_stays_out_of_full_screen_and_refuses_a_review() -> None:
    # Arrange
    approvals = _history_mocks(3)
    rows = [replace(ROWS[0], id=number) for number in (1, 2, 3)]
    app = _app(lambda notify: list(rows))
    notes = _notes(app)
    # Act
    seen = asyncio.run(
        _around_reload(
            app, rows, lambda app: (*_view_state(app)[:2], _cursor(app)), "enter escape j", "ctrl+o", "a", "j a"
        )
    )
    # Assert
    second, third = "acme/widgets#2", "acme/widgets#3"
    assert seen == [(False, second, second), (False, second, second), (False, second, second), (False, third, third)]
    assert [route.called for route in approvals] == [False, False, True]
    assert notes == ["#1 is no longer in the list.", MOVED, "Done: approve the pull request."]


@respx.mock
@pytest.mark.parametrize(("keys", "recorded"), [(("]", ""), 2), (("", "]"), 1)], ids=["updated", "appended"])
def test_history_keeps_the_picked_pull_request_while_a_refresh_moved_the_cursor(
    keys: tuple[str, str], recorded: int
) -> None:
    # Arrange
    approvals = _history_mocks(2)
    rows = [replace(ROWS[0], id=number) for number in (1, 2, 3)]
    app = _app(lambda notify: list(rows))
    notes = _notes(app)
    # Act
    seen = asyncio.run(
        _around_reload(app, rows, lambda app: [view.key for view in app.history], *keys, "ctrl+o", "ctrl+n", "a")
    )
    # Assert
    first = "acme/widgets#1"
    assert not any(route.called for route in approvals)
    assert seen == [[first] * recorded, *[[first, first]] * 4]
    assert notes == ["#1 is no longer in the list."] * 2 + [MOVED]


async def _back_and_approve_queued(app: InboxApp) -> None:
    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await pilot.press("enter", "escape", "j")
        await _settle(app, pilot)
        # Both keys are queued before either is handled, unlike pilot.press.
        app.post_message(events.Key("ctrl+o", None))
        app.post_message(events.Key("a", "a"))
        await _settle(app, pilot)


@respx.mock
def test_a_review_key_queued_behind_a_history_key_approves_the_restored_pull_request() -> None:
    # Arrange
    approvals = _history_mocks(1)
    app = _app(lambda notify: [replace(ROWS[0], id=number) for number in (1, 2, 3)])
    # Act
    asyncio.run(_back_and_approve_queued(app))
    # Assert
    assert [route.called for route in approvals] == [True, False, False]


THREE: Final = [replace(ROWS[0], id=number) for number in (1, 2, 3)]
MERGED: Final = {"id": 1, "title": "Fix it", "state": "OPEN", "source": {"branch": {"name": "fix"}}}
APPROVE_1: Final = "POST widgets/pullrequests/1/approve"
MERGE_1: Final = "POST widgets/pullrequests/1/merge"


def _writes() -> list[str]:
    writes: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/2.0/repositories/acme/")
        last = path.rpartition("/")[2]
        if request.method != "GET":
            writes.append(f"{request.method} {path}")
            return httpx.Response(200, json=MERGED if last == "merge" else {})
        return httpx.Response(200, json={"id": int(last)}) if last.isdigit() else page([])

    respx.route().mock(side_effect=answer)
    return writes


# Posted back to back, as a paste or keys typed while the app is busy arrive; pilot.press waits between keys.
def _queue(app: InboxApp, *keys: str) -> None:
    for key in keys:
        app.post_message(events.Key(key, {"slash": "/", "space": " "}.get(key, key if len(key) == 1 else None)))


async def _queued[T](app: InboxApp, read: Callable[[InboxApp], T], before: str, *keys: str) -> T:
    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await pilot.press(*before.split())
        await _settle(app, pilot)
        _queue(app, *keys)
        await _settle(app, pilot)
        return read(app)


@respx.mock
@pytest.mark.parametrize(
    ("keys", "text"), [("slash a p i", "api"), ("slash m", "m"), ("space slash a", "a")], ids=["api", "m", "menu"]
)
def test_keys_queued_behind_slash_type_into_the_search(keys: str, text: str) -> None:
    # Arrange
    writes = _writes()
    app = _app(lambda notify: THREE)
    # Act
    seen = asyncio.run(
        _queued(app, lambda app: (app.typing, app.filters.text, len(app.screen_stack)), "", *keys.split())
    )
    # Assert
    assert seen == (True, text, 1)
    assert writes == []


@respx.mock
def test_a_review_key_queued_before_a_filter_that_moves_the_cursor_asks_to_pick_again() -> None:
    # Arrange
    writes = _writes()
    app = _app(lambda notify: [THREE[0], replace(THREE[1], draft=True), THREE[2]])
    notes = _notes(app)
    # Act
    seen = asyncio.run(_queued(app, _cursor, "j", "a", "space", "f", "d"))
    # Assert
    assert seen == "acme/widgets#1"
    assert writes == []
    assert notes == [MOVED]


async def _refresh_behind_a_move(app: InboxApp) -> str:
    async with app.run_test() as pilot:
        await _settle(app, pilot)
        inbox = app.screen_stack[0].query_one("#inbox", DataTable)
        # What `j j` does; the refresh lands before the RowHighlighted of the moves is handled.
        inbox.action_cursor_down()
        inbox.action_cursor_down()
        app._loaded(THREE[:2])  # ruff: ignore[private-member-access]
        _queue(app, "a")
        await _settle(app, pilot)
        return _cursor(app)


@respx.mock
def test_a_review_key_after_a_refresh_removed_the_row_the_cursor_moved_to_asks_to_pick_again() -> None:
    # Arrange
    writes = _writes()
    app = _app(lambda notify: THREE)
    notes = _notes(app)
    # Act
    seen = asyncio.run(_refresh_behind_a_move(app))
    # Assert
    assert seen == "acme/widgets#1"
    assert writes == []
    assert notes == [MOVED]


@respx.mock
def test_keys_queued_behind_enter_act_on_the_full_screen_pull_request() -> None:
    # Arrange
    writes = _writes()
    app = _app(lambda notify: THREE)
    # Act
    seen = asyncio.run(_queued(app, lambda app: _view_state(app)[:2], "", "enter", "j", "a"))
    # Assert
    assert seen == (True, "acme/widgets#1")
    assert writes == [APPROVE_1]


@respx.mock
@pytest.mark.parametrize(
    ("before", "keys", "expected"),
    [
        ("enter z a", "", []),
        ("enter space f m", "", []),
        ("enter", "z a", []),
        ("enter", "space f m", []),
        ("enter", "z escape", []),
        ("enter", "a", [APPROVE_1]),
    ],
    ids=["fold", "filter", "queued-fold", "queued-filter", "escape", "approve"],
)
def test_a_prefix_in_full_screen_swallows_its_next_key(before: str, keys: str, expected: list[str]) -> None:
    # Arrange
    writes = _writes()
    app = _app(lambda notify: THREE)
    # Act
    seen = asyncio.run(_queued(app, lambda app: (len(app.screen_stack), _view_state(app)[:2]), before, *keys.split()))
    # Assert
    assert seen == (1, (True, "acme/widgets#1"))
    assert writes == expected


@respx.mock
@pytest.mark.parametrize(
    ("keys", "expected"), [("enter enter", [MERGE_1]), ("enter escape", [])], ids=["enter", "escape"]
)
def test_a_second_key_queued_on_the_merge_prompt_closes_it_once(keys: str, expected: list[str]) -> None:
    # Arrange
    writes = _writes()
    app = _app(lambda notify: THREE)
    # Act
    seen = asyncio.run(_queued(app, lambda app: len(app.screen_stack), "m", *keys.split()))
    # Assert
    assert seen == 1
    assert writes == expected


async def _text_prompt(app: InboxApp, *keys: str) -> tuple[list[str | None], int]:
    answers: list[str | None] = []
    async with app.run_test() as pilot:
        await _settle(app, pilot)
        app.push_screen(TextScreen("Text", "hi"), answers.append)
        await _settle(app, pilot)
        _queue(app, *keys)
        await _settle(app, pilot)
        return answers, len(app.screen_stack)


@respx.mock
@pytest.mark.parametrize(
    ("keys", "expected"), [("enter enter", ["hi"]), ("enter escape", [None])], ids=["enter", "escape"]
)
def test_a_second_key_queued_on_a_text_prompt_closes_it_once(keys: str, expected: list[str | None]) -> None:
    # Arrange
    writes = _writes()
    app = _app(lambda notify: THREE)
    # Act
    seen = asyncio.run(_text_prompt(app, *keys.split()))
    # Assert
    assert seen == (expected, 1)
    assert writes == []


def _thread_rows(app: InboxApp) -> tuple[int, tuple[str, ...]]:
    table = app.query_one("#threads", DataTable)
    return table.row_count, tuple(str(cell) for cell in table.get_row_at(0))


async def _stale(
    app: InboxApp, started: threading.Event, release: threading.Event
) -> list[tuple[int, tuple[str, ...]]]:
    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await pilot.press("]", "3")
        if not await asyncio.to_thread(started.wait, 5):
            raise TimeoutError
        await pilot.press("2", "j", "3")
        await _until(app, pilot, lambda: app.query_one("#threads", DataTable).row_count == 1)
        fresh = _thread_rows(app)
        release.set()
        await _settle(app, pilot)
        return [fresh, _thread_rows(app)]


def _blocked_by(started: threading.Event, release: threading.Event) -> Callable[[httpx.Request], httpx.Response]:
    def blocked(request: httpx.Request) -> httpx.Response:
        started.set()
        release.wait(5)
        return page([{"id": 1, "content": {"raw": "Stale"}, "user": {"uuid": ME, "display_name": "Me"}}])

    return blocked


@respx.mock
def test_a_threads_load_of_a_row_left_behind_never_reaches_the_table(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    monkeypatch.setattr(preview, "PREVIEW_DELAY", 0)
    started, release = threading.Event(), threading.Event()
    widgets = f"{REPOS}/widgets/pullrequests/1"
    respx.get(widgets).mock(return_value=httpx.Response(200, json={"id": 1, "source": {"branch": {"name": "fix"}}}))
    respx.get(f"{widgets}/mergeability/checks").mock(return_value=page([]))
    respx.get(f"{widgets}/comments").mock(side_effect=_blocked_by(started, release))
    fresh = {"id": 5, "content": {"raw": "Fresh"}, "user": {"uuid": ME, "display_name": "Me"}}
    respx.get(f"{REPOS}/gadgets/pullrequests/2/comments").mock(return_value=page([fresh]))
    # Act
    shown = asyncio.run(_stale(_app(lambda notify: ROWS), started, release))
    # Assert
    assert shown == [(1, ("", "Me", "", "Fresh", ""))] * 2


async def _debounce(app: InboxApp) -> None:
    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await pilot.press("j", "j", "j")
        panel = app.query_one(PreviewPanel)
        await _until(app, pilot, lambda: ("acme/widgets#14", "summary") in panel.cache)


@respx.mock
def test_fast_cursor_moves_load_the_preview_once_for_the_last_row(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    monkeypatch.setattr(preview, "PREVIEW_DELAY", 1.0)
    details = {
        number: respx.get(f"{REPOS}/widgets/pullrequests/{number}").mock(
            return_value=httpx.Response(200, json={"id": number, "source": {"branch": {"name": "add"}}})
        )
        for number in range(11, 16)
    }
    respx.get(f"{REPOS}/widgets/pullrequests/14/mergeability/checks").mock(return_value=page([]))
    app = _app(lambda notify: PILOT_ROWS)
    # Act
    asyncio.run(_debounce(app))
    # Assert
    assert {number: route.call_count for number, route in details.items()} == {11: 0, 12: 0, 13: 0, 14: 1, 15: 0}


async def _thread_actions(app: InboxApp) -> list[str]:
    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await pilot.press("slash", *"review", "enter")
        await _settle(app, pilot)
        await pilot.press("]", "3")
        seen = [_cursor(app)]
        for keys in ("n", *"new", "enter"), ("r", *"reply", "enter"), ("u",), ("T", "n", *"todo", "enter"):
            await _settle(app, pilot)
            await pilot.press(*keys)
            await _settle(app, pilot)
            seen.append(_cursor(app))
        return seen


@respx.mock
def test_the_threads_and_tasks_tabs_act_on_their_own_rows_and_never_on_the_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    monkeypatch.setattr(preview, "PREVIEW_DELAY", 0)
    prs = f"{REPOS}/widgets/pullrequests/11"
    respx.get(prs).mock(return_value=httpx.Response(200, json={"id": 11, "source": {"branch": {"name": "add"}}}))
    respx.get(f"{prs}/mergeability/checks").mock(return_value=page([]))
    root = {"id": 1, "content": {"raw": "Why?"}, "user": {"uuid": "{ann}", "display_name": "Ann"}}
    respx.get(f"{prs}/comments").mock(return_value=page([root]))
    respx.get(f"{prs}/tasks").mock(return_value=page([]))
    comments = respx.post(f"{prs}/comments").mock(return_value=httpx.Response(201, json={"id": 3}))
    tasks = respx.post(f"{prs}/tasks").mock(return_value=httpx.Response(201, json={"id": 9}))
    reopened = respx.delete(f"{prs}/comments/1/resolve").mock(return_value=httpx.Response(200, json={}))
    unapproved = respx.delete(f"{prs}/approve").mock(return_value=httpx.Response(204))
    app = _app(lambda notify: PILOT_ROWS)
    notes = _notes(app)
    # Act
    seen = asyncio.run(_thread_actions(app))
    # Assert
    assert seen == ["acme/widgets#11"] * 5
    assert [json.loads(call.request.content) for call in comments.calls] == [
        {"content": {"raw": "new"}},
        {"content": {"raw": "reply"}, "parent": {"id": 1}},
    ]
    assert json.loads(tasks.calls.last.request.content) == {"content": {"raw": "todo"}}
    assert (reopened.called, unapproved.called) == (True, False)
    assert notes == ["Thread added.", "Reply added.", "Thread reopened.", "Task added."]


async def _palette(app: InboxApp, pilot: Pilot[None], query: str, hits: int = 1) -> None:
    await pilot.press("ctrl+p", *query)
    await _until(app, pilot, lambda: app.screen.query_one("CommandList").option_count >= hits)
    await _settle(app, pilot)
    await pilot.press("enter")
    await _settle(app, pilot)


async def _jump_and_approve(app: InboxApp) -> tuple[bool, str | None, int, int, int]:
    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await pilot.press("enter")
        await _settle(app, pilot)
        await _palette(app, pilot, "#3")
        base = app.screen_stack[0]
        state = (base.has_class(FULLSCREEN), _cursor(app), _panel(app), len(app.screen_stack), len(app.history))
        await pilot.press("a")
        await _settle(app, pilot)
        return state


@respx.mock
def test_the_palette_jumps_to_a_pull_request_by_number_and_a_approves_it() -> None:
    # Arrange
    approvals = _history_mocks(3)
    app = _app(lambda notify: [replace(ROWS[0], id=number) for number in (1, 2, 3)])
    # Act
    state = asyncio.run(_jump_and_approve(app))
    # Assert
    assert state == (False, "acme/widgets#3", 2, 1, 3)
    assert [route.called for route in approvals] == [False, False, True]


async def _command_titles(app: InboxApp, *keys: str) -> list[str]:
    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await pilot.press(*keys)
        await _settle(app, pilot)
        return sorted(command.title for command in app.get_system_commands(app.screen_stack[0]))


def test_the_palette_lists_the_system_commands_and_no_review_command() -> None:
    # Arrange
    refreshing = InboxApp(
        lambda notify: ROWS, TuiSettings(refresh_interval=0, refresh_key=True), _workspace(), lambda: ME
    )
    # Act
    plain = asyncio.run(_command_titles(_app(lambda notify: ROWS)))
    full = asyncio.run(_command_titles(refreshing, "enter"))
    # Assert
    shared = ["Keys", "Quit", "Run pipeline", "Screenshot", "Theme"]
    filters = [f"Filter: {name}" for name in ("builds✓", "my-review", "no-drafts", "tasks")]
    assert plain == sorted([*shared, *filters])
    assert full == sorted([*shared, "Refresh"])


REVIEW_KEYS: Final = ["c Request changes", "x Withdraw request", "m Merge", "[ Previous tab", "] Next tab"]
TAB_KEYS: Final = ["t Threads", "T Tasks"]
GLOBAL_KEYS: Final = ["/ Search", "? Keys", "p Run pipeline", "q Quit"]
SEQUENCES: Final = ["f Filters", "Space Command palette"]
SUMMARY_KEYS: Final = ["a Approve", "u Withdraw approval", *REVIEW_KEYS, *TAB_KEYS]
TABLE_KEYS: Final = ["a Approve", *REVIEW_KEYS, *TAB_KEYS]


def _menu_keys(app: InboxApp) -> list[str]:
    return [
        f"{'' if entry.enabled else '~'}{entry.display} {entry.description}" for entry in entries(app.screen_stack[0])
    ]


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        ("2", [*SUMMARY_KEYS, *GLOBAL_KEYS, *SEQUENCES]),
        ("3", [*SUMMARY_KEYS, "⏎ Full screen", *GLOBAL_KEYS, *SEQUENCES]),
        ("] 3", ["n New thread", "r Reply", "s Resolve", "u Reopen", *TABLE_KEYS, *GLOBAL_KEYS, *SEQUENCES]),
        (
            "] ] 3",
            ["n New task", "e Edit", "s Resolve", "u Reopen", "d Delete", *TABLE_KEYS, *GLOBAL_KEYS, *SEQUENCES],
        ),
        ("] ] ] 3", [*SUMMARY_KEYS, *GLOBAL_KEYS, *SEQUENCES]),
        ("1", [*GLOBAL_KEYS, *SEQUENCES]),
        ("4", [*GLOBAL_KEYS, *SEQUENCES]),
        ("enter", [*SUMMARY_KEYS, "⏎ Full screen", "? Keys", "p Run pipeline", "q Quit", "Space Command palette"]),
    ],
    ids=["list", "summary", "threads", "tasks", "ci", "navigation", "repositories", "full screen"],
)
def test_the_menu_lists_the_keys_of_the_focused_panel(keys: str, expected: list[str]) -> None:
    # Arrange
    app = _app(lambda notify: PILOT_ROWS)
    # Act
    seen = asyncio.run(_pressed(app, _menu_keys, keys))
    # Assert
    assert seen == [expected]


@pytest.mark.parametrize("path", ["j j j j j j", "j j j j j j j j j z a j"], ids=["section header", "closed row"])
def test_the_review_keys_are_dimmed_not_hidden_on_a_header_and_a_closed_row(path: str) -> None:
    # Arrange
    app = _app(lambda notify: PILOT_ROWS)
    # Act
    (seen,) = asyncio.run(_pressed(app, _menu_keys, path))
    # Assert
    dimmed = [key for key in seen if key.startswith("~")]
    assert dimmed == ["~a Approve", "~u Withdraw approval", "~c Request changes", "~x Withdraw request", "~m Merge"]
    assert "] Next tab" in seen


@respx.mock
def test_edit_and_delete_are_listed_on_my_comment_and_absent_on_someone_elses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    monkeypatch.setattr(preview, "PREVIEW_DELAY", 0)
    prs = f"{REPOS}/gadgets/pullrequests/2"
    respx.get(prs).mock(return_value=httpx.Response(200, json={"id": 2, "source": {"branch": {"name": "add"}}}))
    respx.get(f"{prs}/mergeability/checks").mock(return_value=page([]))
    respx.get(f"{REPOS}/gadgets/pipelines").mock(return_value=page([]))
    respx.get(f"{prs}/tasks").mock(return_value=page([]))
    comments = [
        {"id": 1, "content": {"raw": "Why?"}, "user": {"uuid": "{ann}", "display_name": "Ann"}},
        {"id": 2, "content": {"raw": "So"}, "user": {"uuid": ME, "display_name": "Me"}, "parent": {"id": 1}},
    ]
    respx.get(f"{prs}/comments").mock(return_value=page(comments))
    app = _app(lambda notify: ROWS[1:])
    # Act
    others, mine = asyncio.run(_pressed(app, _menu_keys, "] 3", "enter j"))
    # Assert
    assert not {"e Edit mine", "d Delete mine"} & set(others)
    assert {"e Edit mine", "d Delete mine"} <= set(mine)


@pytest.mark.parametrize("keys", ["] 3", "] ] 3"], ids=["threads", "tasks"])
def test_withdraw_approval_is_not_listed_under_the_thread_and_task_tables(keys: str) -> None:
    # Arrange
    app = _app(lambda notify: PILOT_ROWS)
    # Act
    (seen,) = asyncio.run(_pressed(app, _menu_keys, keys))
    # Assert
    assert not [key for key in seen if "Withdraw approval" in key]
    assert "u Reopen" in seen


def _screen(app: InboxApp) -> tuple[str, int, bool]:
    return type(app.screen).__name__, len(app.screen_stack), app._exit  # ruff: ignore[private-member-access]


@pytest.mark.parametrize("keys", ["space space", "colon", "ctrl+p"])
def test_the_palette_opens_from_space_space_colon_and_ctrl_p_and_escape_closes_it(keys: str) -> None:
    # Arrange
    app = _app(lambda notify: PILOT_ROWS)
    # Act
    seen = asyncio.run(_pressed(app, _screen, keys, "escape"))
    # Assert
    assert seen == [("CommandPalette", 2, False), ("Screen", 1, False)]


@pytest.mark.parametrize("closing", ["escape", "question_mark", "q"])
def test_the_help_opens_on_a_question_mark_and_closes_without_quitting(closing: str) -> None:
    # Arrange
    app = _app(lambda notify: PILOT_ROWS)
    # Act
    seen = asyncio.run(_pressed(app, _screen, "question_mark", closing))
    # Assert
    assert seen == [(HelpScreen.__name__, 2, False), ("Screen", 1, False)]


@respx.mock
def test_the_help_opens_on_top_of_a_pushed_screen_and_closes_back_to_it() -> None:
    # Arrange
    respx.get(REPOS).mock(return_value=page([{"full_name": "acme/widgets"}]))
    app = _app(lambda notify: [])
    # Act
    seen = asyncio.run(_pressed(app, _screen, "p", "question_mark", "escape", "escape"))
    # Assert
    assert [(name, depth) for name, depth, _quit in seen] == [
        ("RepositoriesScreen", 2),
        ("HelpScreen", 3),
        ("RepositoriesScreen", 2),
        ("Screen", 1),
    ]


def _where(app: InboxApp) -> tuple[int, str, bool, str, str]:
    base = app.screen_stack[0]
    return (
        _panel(app),
        base.query_one(PreviewPanel).tab,
        base.has_class(FULLSCREEN),
        _cursor(app),
        _status_line(app)[1],
    )


def test_history_walks_back_and_forward_over_panel_tab_and_full_screen() -> None:
    # Arrange
    app = _app(lambda notify: PILOT_ROWS)
    row = "acme/widgets#11"
    back, forward = ["ctrl+o"] * 4, ["ctrl+n"] * 4
    # Act
    seen = asyncio.run(_pressed(app, _where, "3", "]", "2", "enter", *back, *forward))
    # Assert
    assert seen == [
        (3, "summary", False, row, "For you │ ⟲ 2/2"),
        (3, "threads", False, row, "For you │ ⟲ 3/3"),
        (2, "threads", False, row, "For you │ ⟲ 4/4"),
        (3, "threads", True, row, "For you │ ⟲ 5/5"),
        (2, "threads", False, row, "For you │ ⟲ 4/5"),
        (3, "threads", False, row, "For you │ ⟲ 3/5"),
        (3, "summary", False, row, "For you │ ⟲ 2/5"),
        (2, "summary", False, row, "For you │ ⟲ 1/5"),
        (3, "summary", False, row, "For you │ ⟲ 2/5"),
        (3, "threads", False, row, "For you │ ⟲ 3/5"),
        (2, "threads", False, row, "For you │ ⟲ 4/5"),
        (3, "threads", True, row, "For you │ ⟲ 5/5"),
    ]


def test_history_back_to_a_pull_request_hidden_by_a_toggled_filter_keeps_the_cursor_and_says_so() -> None:
    # Arrange
    app = _app(lambda notify: PILOT_ROWS)
    notes = _notes(app)
    # Act
    seen = asyncio.run(_pressed(app, _where, "j", "3", "space f d", "ctrl+o"))
    # Assert
    first = "acme/widgets#11"
    assert seen == [
        (2, "summary", False, "acme/widgets#12", "For you"),
        (3, "summary", False, "acme/widgets#12", "For you │ ⟲ 2/2"),
        (3, "summary", False, first, "For you │ ⟲ 2/2"),
        (2, "summary", False, first, "For you │ ⟲ 1/2"),
    ]
    assert notes == ["#12 is no longer in the list."]


def test_history_back_unfolds_the_section_of_the_pull_request() -> None:
    # Arrange
    app = _app(lambda notify: PILOT_ROWS)
    # Act
    seen = asyncio.run(
        _pressed(
            app,
            lambda app: (_panel(app), _cursor(app), sorted(app.folded)),
            "j j j j j j j",
            "3",
            "2",
            "z a",
            "ctrl+o",
        )
    )
    # Assert
    assert seen == [
        (2, "acme/widgets#21", ["closed"]),
        (3, "acme/widgets#21", ["closed"]),
        (2, "acme/widgets#21", ["closed"]),
        (2, "section:yours", ["closed", "yours"]),
        (3, "acme/widgets#21", ["closed"]),
    ]


def test_history_back_clears_a_search_text_that_hides_the_pull_request() -> None:
    # Arrange
    app = _app(lambda notify: PILOT_ROWS)
    # Act
    seen = asyncio.run(_pressed(app, _filter_cursor, "slash r e t r y enter", "ctrl+o"))
    # Assert
    assert seen == [("acme/widgets#14", "retry"), ("acme/widgets#11", "")]


def _filter_cursor(app: InboxApp) -> tuple[str, str]:
    return _cursor(app), app.filters.text


def test_tab_cycles_the_panels_and_never_goes_forward_in_the_history() -> None:
    # Arrange
    app = _app(lambda notify: PILOT_ROWS)
    # Act
    seen = asyncio.run(_pressed(app, _where, "4", "ctrl+o", "tab"))
    # Assert
    row = "acme/widgets#11"
    assert seen == [
        (4, "summary", False, row, "For you │ ⟲ 2/2"),
        (2, "summary", False, row, "For you │ ⟲ 1/2"),
        (3, "summary", False, row, "For you │ ⟲ 2/2"),
    ]


async def _repository_hit(app: InboxApp) -> tuple[str, int, list[str]]:
    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await pilot.press("3")
        await _palette(app, pilot, "acme/gadgets", hits=2)
        return app.filters.text, _panel(app), app.keys


async def _number_hit(app: InboxApp, query: str) -> str:
    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await _palette(app, pilot, query, hits=2)
        return _cursor(app)


@respx.mock
def test_the_palette_filters_by_repository_like_a_search_and_focuses_the_list() -> None:
    # Arrange
    app = _app(lambda notify: ROWS)
    # Act
    text, panel, keys = asyncio.run(_repository_hit(app))
    # Assert
    assert (text, panel) == ("acme/gadgets", 2)
    assert [key for key in keys if not key.startswith("section:")] == ["acme/gadgets#2"]


@pytest.mark.parametrize(("ids", "query", "landed"), [((123, 12), "#12", 12), ((11, 1), "#1", 1)])
def test_the_palette_ranks_the_exact_number_before_a_longer_one_that_starts_with_it(
    ids: tuple[int, int], query: str, landed: int
) -> None:
    # Arrange
    app = _app(lambda notify: [replace(ROWS[0], id=number, title="Alpha") for number in ids])
    # Act
    cursor = asyncio.run(_number_hit(app, query))
    # Assert
    assert cursor == f"acme/widgets#{landed}"


@respx.mock
@pytest.mark.parametrize("path", ["j j j j j j", "j j j j j j j j j z a j"], ids=["section header", "closed row"])
def test_space_a_on_a_header_or_a_closed_row_sends_nothing_and_the_menu_dims_a(path: str) -> None:
    # Arrange
    approvals = respx.post(url__regex=r"/approve$").mock(return_value=httpx.Response(200, json={}))
    app = _app(lambda notify: PILOT_ROWS)
    notes = _notes(app)
    # Act
    seen = asyncio.run(_pressed(app, lambda app: ("~a Approve" in _menu_keys(app), _menu(app)[0]), path, "space", "a"))
    # Assert
    assert seen == [(True, False), (True, True), (True, False)]
    assert not approvals.called
    assert notes == []


def test_space_m_opens_the_merge_prompt_of_the_pull_request_on_screen() -> None:
    # Arrange
    app = _app(lambda notify: ROWS)
    # Act
    seen = asyncio.run(
        _pressed(app, lambda app: (len(app.screen_stack), getattr(app.screen, "prompt", "")), "j", "space m")
    )
    # Assert
    assert seen == [(1, ""), (2, "#2 Add it")]


async def _back_and_withdraw_queued(app: InboxApp) -> None:
    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await pilot.press("]", "3", "2")
        await _settle(app, pilot)
        # Both keys are queued before either is handled, unlike pilot.press.
        for key in ("ctrl+o", "u"):
            app.post_message(events.Key(key, key if len(key) == 1 else None))
        await _settle(app, pilot)


@respx.mock
def test_keys_posted_back_to_back_after_ctrl_o_act_on_the_restored_focus_and_send_nothing() -> None:
    # Arrange
    withdrawals = respx.delete(url__regex=r"/approve$").mock(return_value=httpx.Response(200, json={}))
    respx.get(url__regex=r"/pullrequests/1$").mock(return_value=httpx.Response(200, json={"id": 1}))
    respx.get(url__regex=r"/(mergeability/checks|comments|tasks|pipelines)$").mock(return_value=page([]))
    app = _app(lambda notify: [replace(ROWS[0], id=number) for number in (1, 2, 3)])
    # Act
    asyncio.run(_back_and_withdraw_queued(app))
    # Assert
    assert not withdrawals.called


def _help_text(app: InboxApp) -> str:
    table = app.screen.query_one(DataTable)
    return "\n".join(" ".join(str(cell) for cell in table.get_row_at(row)) for row in range(table.row_count))


def test_the_help_lists_the_keys_the_sequences_and_the_disabled_rows() -> None:
    # Arrange
    app = _app(lambda notify: PILOT_ROWS)
    # Act
    (seen,) = asyncio.run(_pressed(app, _help_text, "question_mark"))
    # Assert
    for row in ("Space f m/b/t/d", "z a", "Space Space", "Search", "Run pipeline", "Quit", "Previous tab", "^o"):
        assert row in seen


def _menu_text(app: InboxApp) -> str:
    console = Console(width=300, file=io.StringIO())
    console.print(app.screen_stack[0].query_one(WhichKey).content)
    return console.file.getvalue()  # type: ignore[attr-defined]


def test_the_menu_shows_the_keys_after_a_real_space_press() -> None:
    # Arrange
    app = _app(lambda notify: PILOT_ROWS)
    # Act
    closed, opened = asyncio.run(_pressed(app, _menu_text, "j", "space"))
    # Assert
    assert not closed.strip()
    assert all(text in opened for text in ("Approve", "Search", "Quit", "Command palette", "Filters"))


async def _history_size(app: InboxApp, keys: tuple[str, ...]) -> tuple[int, int, int, int]:
    async with app.run_test() as pilot:
        await _settle(app, pilot)
        for _round in range(30):
            await pilot.press("2", "1")
        await _settle(app, pilot)
        size = len(app.history)
        await pilot.press(*keys)
        await _settle(app, pilot)
        return size, app.at, _panel(app), len(app.history)


def test_history_keeps_the_last_fifty_views() -> None:
    # Arrange
    app = _app(lambda notify: PILOT_ROWS)
    # Act
    size, at, _panel_number, _length = asyncio.run(_history_size(app, ()))
    # Assert
    assert (size, at) == (50, 49)


@pytest.mark.parametrize("forward", ["ctrl+i", "ctrl+n"])
def test_history_goes_forward_with_ctrl_i_and_ctrl_n(forward: str) -> None:
    # Arrange
    app = _app(lambda notify: PILOT_ROWS)
    # Act
    seen = asyncio.run(_pressed(app, lambda app: (app.at, _panel(app)), "3", "ctrl+o", forward))
    # Assert
    assert seen == [(1, 3), (0, 2), (1, 3)]


def test_history_does_not_move_while_typing_a_search() -> None:
    # Arrange
    app = _app(lambda notify: PILOT_ROWS)
    # Act
    seen = asyncio.run(_pressed(app, lambda app: (app.at, app.typing, _panel(app)), "3", "slash", "ctrl+o"))
    # Assert
    assert seen == [(1, False, 3), (1, True, 2), (1, True, 2)]


async def _jump_then_key(app: InboxApp, target: str, key: str) -> None:
    async with app.run_test() as pilot:
        await _settle(app, pilot)
        app.jump(target)
        # The key is queued before the cursor's highlight is handled, unlike pilot.press.
        app.post_message(events.Key(key, key))
        await _settle(app, pilot)


@respx.mock
def test_a_key_queued_right_after_a_jump_acts_on_the_pull_request_jumped_to() -> None:
    # Arrange
    approvals = _history_mocks(3)
    app = _app(lambda notify: [replace(ROWS[0], id=number) for number in (1, 2, 3)])
    # Act
    asyncio.run(_jump_then_key(app, "acme/widgets#3", "a"))
    # Assert
    assert [route.called for route in approvals] == [False, False, True]


@respx.mock
def test_a_jump_to_a_pull_request_a_refresh_removed_refuses_a_review_and_says_so() -> None:
    # Arrange
    approvals = _history_mocks(1)
    app = _app(lambda notify: [replace(ROWS[0], id=number) for number in (1, 2, 3)])
    notes = _notes(app)
    # Act
    asyncio.run(_jump_then_key(app, "acme/widgets#9", "a"))
    # Assert
    assert not any(route.called for route in approvals)
    assert notes == ["#9 is no longer in the list.", MOVED]


def _comments_after(release: threading.Event) -> Callable[[httpx.Request], httpx.Response]:
    def comments(request: httpx.Request) -> httpx.Response:
        release.wait(5)
        return page([{"id": 1, "content": {"raw": "Mine"}, "user": {"uuid": ME, "display_name": "Me"}}])

    return comments


async def _menu_across_a_load(app: InboxApp, release: threading.Event) -> tuple[str, str]:
    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await pilot.press("]", "3", "space")
        before = _menu_text(app)
        release.set()
        await _until(app, pilot, lambda: app.query_one("#threads", DataTable).row_count == 1)
        await _settle(app, pilot)
        return before, _menu_text(app)


@respx.mock
def test_the_menu_lists_edit_when_a_tab_load_puts_my_comment_under_the_cursor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    monkeypatch.setattr(preview, "PREVIEW_DELAY", 0)
    prs = f"{REPOS}/widgets/pullrequests/1"
    release = threading.Event()
    respx.get(prs).mock(return_value=httpx.Response(200, json={"id": 1, "source": {"branch": {"name": "add"}}}))
    respx.get(f"{prs}/mergeability/checks").mock(return_value=page([]))
    respx.get(f"{REPOS}/widgets/pipelines").mock(return_value=page([]))
    respx.get(f"{prs}/tasks").mock(return_value=page([]))
    respx.get(f"{prs}/comments").mock(side_effect=_comments_after(release))
    app = _app(lambda notify: ROWS[:1])
    # Act
    before, after = asyncio.run(_menu_across_a_load(app, release))
    # Assert
    assert "Edit mine" not in before
    assert "Edit mine" in after


@respx.mock
@pytest.mark.parametrize("tabs", ["]", "] ]"], ids=["threads", "tasks"])
def test_a_tab_table_forgets_the_pull_request_when_the_cursor_is_on_a_header(tabs: str) -> None:
    # Arrange
    writes = _writes()
    app = _app(lambda notify: THREE)
    # Act
    seen = asyncio.run(
        _queued(
            app,
            lambda app: (_cursor(app).startswith(HEADER), [t.pr_id for t in app.query(TabTable)]),
            f"{tabs} 3 2 k 3",
            "n",
            "h",
            "i",
            "enter",
        )
    )
    # Assert
    assert seen == (True, [None, None, None])
    assert writes == []


async def _focus_after_a_prefix(app: InboxApp) -> tuple[str, int]:
    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await pilot.press("]", "3")
        await _settle(app, pilot)
        _queue(app, "ctrl+o", "z")
        await _settle(app, pilot)
        _queue(app, "a")
        await _settle(app, pilot)
        return app.prefix, len(app.screen_stack)


@respx.mock
def test_a_focus_change_landing_after_a_prefix_does_not_clear_it() -> None:
    # Arrange
    writes = _writes()
    app = _app(lambda notify: THREE)
    # Act
    seen = asyncio.run(_focus_after_a_prefix(app))
    # Assert
    assert seen == ("", 1)
    assert writes == []


async def _selected_after_a_move(app: InboxApp, stale: bool) -> tuple[bool, str]:
    async with app.run_test() as pilot:
        await _settle(app, pilot)
        inbox = app.query_one("#inbox", DataTable)
        first = _cursor(app)
        await pilot.press("j")
        await _settle(app, pilot)
        key = first if stale else _cursor(app)
        inbox.post_message(DataTable.RowSelected(inbox, inbox.cursor_row, RowKey(key)))
        await _settle(app, pilot)
        return app.screen_stack[0].has_class(FULLSCREEN), app.query_one(PreviewPanel).key or ""


@respx.mock
@pytest.mark.parametrize(
    ("stale", "expected"),
    [(True, (False, "acme/widgets#2")), (False, (True, "acme/widgets#2"))],
    ids=["stale", "current"],
)
def test_a_selection_expands_only_the_row_under_the_cursor(stale: bool, expected: tuple[bool, str]) -> None:
    # Arrange
    writes = _writes()
    app = _app(lambda notify: THREE)
    # Act
    seen = asyncio.run(_selected_after_a_move(app, stale))
    # Assert
    assert seen == expected
    assert writes == []


async def _click_the_row_under_the_cursor(app: InboxApp) -> tuple[bool, str]:
    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await pilot.click("#inbox", offset=(2, 2))
        await _settle(app, pilot)
        return app.screen_stack[0].has_class(FULLSCREEN), app.query_one(PreviewPanel).key or ""


@respx.mock
def test_a_click_on_the_row_under_the_cursor_opens_it_in_full_screen() -> None:
    # Arrange
    writes = _writes()
    app = _app(lambda notify: THREE)
    # Act
    seen = asyncio.run(_click_the_row_under_the_cursor(app))
    # Assert
    assert seen == (True, "acme/widgets#1")
    assert writes == []

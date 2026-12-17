from __future__ import annotations

import asyncio
import json
import sys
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
from textual.widgets import DataTable
from textual.widgets import Log
from textual.widgets import OptionList
from textual.widgets import Static

from bitbucket_unofficial_cli.config.settings import TuiSettings
from bitbucket_unofficial_cli.runtime.exit_codes import ExitCode
from bitbucket_unofficial_cli.services.inbox import InboxRow
from bitbucket_unofficial_cli.tui.app import InboxApp
from bitbucket_unofficial_cli.tui.sections import age
from bitbucket_unofficial_cli.tui.sections import ci_mark
from bitbucket_unofficial_cli.tui.sections import header
from bitbucket_unofficial_cli.tui.sections import initials
from bitbucket_unofficial_cli.tui.sections import jump
from bitbucket_unofficial_cli.tui.sections import reviewers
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


async def _threads(app: InboxApp) -> list[tuple[int, bool, bool]]:
    seen = []
    async with app.run_test() as pilot:
        await _settle(app, pilot)
        await pilot.press("enter")
        await _settle(app, pilot)
        await pilot.press("t")
        await _settle(app, pilot)
        for keys in (["enter"], ["j"], ["s"]):
            await pilot.press(*keys)
            await _settle(app, pilot)
            seen.append((
                app.screen.query_one(DataTable).row_count,
                app.screen.check_action("edit", ()) is True,
                app.screen.check_action("delete", ()) is True,
            ))
        await pilot.press("n", *"hi", "enter")
        await _settle(app, pilot)
    return seen


@respx.mock
def test_threads_expand_offer_edit_on_mine_only_and_act() -> None:
    # Arrange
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
        ("PREVIEW", "For you"),
        ("LIST", "For you │ /"),
        ("LIST", "For you │ /g 1/2"),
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
def test_the_inbox_keys_stay_on_the_inbox_under_a_pushed_screen() -> None:
    # Arrange
    prs = f"{REPOS}/gadgets/pullrequests/2"
    respx.get(prs).mock(return_value=httpx.Response(200, json={"id": 2, "source": {"branch": {"name": "add"}}}))
    respx.get(f"{prs}/mergeability/checks").mock(return_value=page([]))
    respx.get(f"{REPOS}/gadgets/pipelines").mock(return_value=page([]))
    app = _app(lambda notify: ROWS[1:])
    # Act
    seen = asyncio.run(_steps(app, _screens, "enter", "1", "tab"))
    # Assert
    assert seen == [(1, 2), (2, 2), (2, 2), (2, 2)]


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


def _detail(app: InboxApp) -> tuple[int, str]:
    return len(app.screen_stack), str(app.screen.query_one("#detail", Static).render())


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


@respx.mock
def test_enter_opens_the_detail_of_a_row_of_each_section() -> None:
    # Arrange
    titles = {11: "Review one", 21: "Mine one", 31: "Closed one"}
    for number, title in titles.items():
        prs = f"{REPOS}/widgets/pullrequests/{number}"
        pull_request = {"id": number, "title": title, "state": "OPEN", "source": {"branch": {"name": "add"}}}
        respx.get(prs).mock(return_value=httpx.Response(200, json=pull_request))
        respx.get(f"{prs}/mergeability/checks").mock(return_value=page([]))
    respx.get(f"{REPOS}/widgets/pipelines").mock(return_value=page([]))
    paths = {11: "", 21: "j j j j j j j", 31: "j j j j j j j j j z a j"}
    # Act
    opened = {
        number: asyncio.run(_pressed(_app(lambda notify: PILOT_ROWS), _detail, f"{path} enter".strip()))[-1]
        for number, path in paths.items()
    }
    # Assert
    assert [stack for stack, _text in opened.values()] == [2, 2, 2]
    assert all(titles[number] in text for number, (_stack, text) in opened.items())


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

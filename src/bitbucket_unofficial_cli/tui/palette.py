from __future__ import annotations

from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING
from typing import cast
from typing import override

from textual.command import Hit
from textual.command import Hits
from textual.command import Provider

from bitbucket_unofficial_cli.services.inbox import matches
from bitbucket_unofficial_cli.tui.i18n import _
from bitbucket_unofficial_cli.tui.sections import row_key

if TYPE_CHECKING:
    from bitbucket_unofficial_cli.services.inbox import InboxRow
    from bitbucket_unofficial_cli.tui.app import InboxApp


class _Rows(Provider):
    # The rows the inbox already holds, behind the toggled filters; the palette never makes a request.
    @property
    def rows(self) -> list[InboxRow]:
        app = cast("InboxApp", self.app)
        return [row for row in app.rows if matches(row, replace(app.filters, text=""))]


class PullRequests(_Rows):
    @override
    async def search(self, query: str) -> Hits:
        app = cast("InboxApp", self.app)
        matcher = self.matcher(query)
        for row in self.rows:
            text = f"#{row.id} {row.title} · {row.repository}"
            if (score := matcher.match(text)) > 0:
                score += query.strip().lstrip("#") == str(row.id)
                yield Hit(score, matcher.highlight(text), partial(app.jump, row_key(row)), text=text)


class Repositories(_Rows):
    @override
    async def search(self, query: str) -> Hits:
        app = cast("InboxApp", self.app)
        matcher = self.matcher(query)
        for slug in dict.fromkeys(row.repository for row in self.rows):
            if (score := matcher.match(slug)) > 0:
                help_text = _("Show only the pull requests of this repository")
                yield Hit(
                    score, matcher.highlight(slug), partial(app.filter_repository, slug), text=slug, help=help_text
                )


__all__ = ["PullRequests", "Repositories"]

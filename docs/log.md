# Directory Update Log

## 2026-12-17

* **Change**: [`tui-roadmap.md`](tui-roadmap.md) records that a click's
  selection expands only the row still under the cursor (`1.11.4`).

* **Change**: [`tui-roadmap.md`](tui-roadmap.md) records that keys arriving in
  one batch behave as when typed one by one (`1.11.1`), in the safety
  decisions of phase 7.

* **Change**: [`tui-roadmap.md`](tui-roadmap.md) marks phase 8 delivered in
  `1.11.0` and records its decisions: the which-key menu, dimmed and absent
  keys, help, the palette and its lack of review commands, the history, and
  the Esc fix on pushed screens.
* **Change**: [`coverage.md`](coverage.md) adds the 1.11.0 `bitbucket tui` row:
  which-key menu, help, palette and history.

* **Change**: [`tui-roadmap.md`](tui-roadmap.md) marks phase 7 delivered in
  `1.10.0` and records its decisions: the tabs, the keys per tab, full screen,
  loading, the safety of review keys, what was replaced and what is not shown.
* **Change**: [`coverage.md`](coverage.md) adds the 1.10.0 `bitbucket tui` row:
  preview tabs, full screen and review keys from the list.

## 2026-12-15

* **Change**: [`tui-roadmap.md`](tui-roadmap.md) records that a mouse click on
  another panel ends the search mode and keeps its text.
* **Change**: [`tui-roadmap.md`](tui-roadmap.md) records that the internal
  route honors `sort`, checked read-only against a live workspace.
* **Change**: [`tui-roadmap.md`](tui-roadmap.md) marks phase 6 delivered in
  `1.9.0` and records its decisions: the sections, folding, the recently closed
  query, the search mode and the `Space f` filters.
* **Change**: [`coverage.md`](coverage.md) adds the 1.9.0 `bitbucket tui` row:
  sections, search, filters under `Space f` and recently closed.

* **Change**: [`tui-roadmap.md`](tui-roadmap.md) marks phase 5 delivered in
  `1.8.0` and records its decisions: the theme, the focus keys, Tab on pushed
  screens, the four panels, the status line and the strings.
* **Change**: [`coverage.md`](coverage.md) adds the 1.8.0 `bitbucket tui` row:
  four numbered panels, focus keys and status line.
* **Change**: [`tui-roadmap.md`](tui-roadmap.md) adds phases 5 to 8, the
  redesign of `bitbucket tui` up to its MVP, and records the redesign
  decisions: the panels, focus, search, which-key, palette, history, theme
  and English-only strings.

## 2026-12-02

* **Change**: [`tui-roadmap.md`](tui-roadmap.md) marks phase 4 delivered in
  `1.7.0`, so every phase is done, and records its decisions: the keys, the
  YAML parsing, the typed confirmation and plain variables.
* **Change**: [`coverage.md`](coverage.md) adds the custom pipelines row of
  `bitbucket tui`.
* **Change**: `skills/bitbucket-pipelines/SKILL.md` points interactive custom
  pipeline runs at `bitbucket tui`.
* **Change**: [`tui-roadmap.md`](tui-roadmap.md) marks phase 3 delivered in
  `1.6.0` and records its decisions: the keys, thread grouping, ownership and
  general-only new threads.
* **Change**: [`coverage.md`](coverage.md) adds the comment threads and tasks
  row of `bitbucket tui`.
* **Change**: `skills/bitbucket-pull-requests/SKILL.md` points interactive
  comment threads and tasks at `bitbucket tui`.
* **Change**: [`tui-roadmap.md`](tui-roadmap.md) marks phase 2 delivered in
  `1.5.0` and records its decisions: the detail, the keys, the merge wait and
  the pipelines of the source branch.
* **Change**: [`coverage.md`](coverage.md) adds the pull request detail row of
  `bitbucket tui`.
* **Change**: `skills/bitbucket-pull-requests/SKILL.md` points interactive
  review, merge and failed builds at `bitbucket tui`.
* **Change**: [`tui-roadmap.md`](tui-roadmap.md) marks phase 1 delivered in
  `1.4.0` and records its decisions: the scope table, the `RateLimitError`
  wait, the inbox query, `task_count` and the `[tui]` settings.
* **Change**: [`coverage.md`](coverage.md) adds the `bitbucket tui` row.
* **Change**: [`tui-roadmap.md`](tui-roadmap.md) records that
  `bitbucket-unofficial-sdk` 1.5.0 calls the internal pull request endpoint,
  so the "Constraints" decision about it is resolved.

## 2026-12-01

* **Addition**: [`tui-roadmap.md`](tui-roadmap.md), the product definition of
  `bitbucket tui` and its four phases.

## 2026-11-17

* **Change**: [`coverage.md`](coverage.md) adds the `1.2.0` pull-request row:
  `--draft`/`--ready` on `bitbucket pr create` and `pr update`, and the SDK
  `draft` field from `bitbucket-unofficial-sdk` 1.1.0.
* **Change**: `pr list` and `pr get` now share the `Draft` column, so
  `skills/bitbucket-pull-requests/SKILL.md` lists `--draft` and `--ready` for
  both commands.

## 2026-11-04

* **Change**: `pylint` is replaced by `ferrolint` and `pylint-gajaguar` moves
  to 3.0, a ferrolint plugin that no longer loads in pylint, as in
  project-template. `make pylint` becomes `make ferrolint`, and `enable` lists
  the `gajaguar-*` symbols because ferrolint does not read the `gajaguar`
  checker name.

## 2026-10-28

* **Change**: the `Makefile` runs `okflint` and `typesafe` at `@latest`, as it
  already ran `conventional-git`, and `toolchain/layering-rule.md` matches.
* **Fix**: the `agents/` notes write `stale_after` as an ISO 8601 date-time with
  offset, because okflint 0.5 rejects a bare date.

## 2026-10-02

* **Change**: the first `make docs-retag` run re-assigned the tags of several
  notes.
* **Addition**: `agents/opencode-mcp-config.md`, and the shared `agents/` notes
  match their template copy again.
* **Addition**: `okf-base.yaml`, `make docs-lint`, `tools/docs-retag.py`,
  `conventions/tag-vocabulary.md` and `toolchain/retag-notes.md`.
* **Addition**: [`agents/`](agents/index.md) with `plugin-identity.md`,
  `install-channels.md`, `agent-skills-format.md`,
  `claude-code-marketplace-install.md`, `claude-code-shell-install.md`,
  `claude-code-install-scopes.md`, `claude-code-skill-invocation.md`,
  `claude-code-plugin-updates.md`, `npx-skills-install.md`,
  `npx-skills-manage.md`, `opencode-skill-discovery.md` and
  `opencode-skill-permissions.md`.
* **Addition**: [`toolchain/claude-plugin.md`](toolchain/claude-plugin.md).
* **Change**: [`roadmap.md`](roadmap.md) and [`coverage.md`](coverage.md) are
  `stable`: 1.0.0 freezes the contract and every SDK row is `done`.
* **Change**: [`coverage.md`](coverage.md) marks the 0.9.0 rows `done`.
* **Change**: [`coverage.md`](coverage.md) marks the 0.8.0 rows `done`.
* **Change**: [`coverage.md`](coverage.md) marks the 0.7.0 rows `done`.
* **Change**: [`coverage.md`](coverage.md) marks the 0.6.0 rows `done`.
* **Change**: [`coverage.md`](coverage.md) marks the 0.5.0 rows `done`.
* **Change**: [`coverage.md`](coverage.md) marks the 0.4.0 rows `done`.
* **Change**: [`coverage.md`](coverage.md) marks the 0.3.0 rows `done`.
* **Addition**: [`architecture/command-conventions.md`](architecture/command-conventions.md)
  for `--yes`, `--from-file`, `--repo` and raw text output.
* **Change**: [`coverage.md`](coverage.md) marks the 0.2.0 rows `done`.
* **Change**: the `AGENTS.md` versioning section links to
  `conventions/versioning.md` instead of restating it.
* **Change**: `conventions/tag-vocabulary.md` states the tag form: lowercase, one
  word by default, no parent prefix.
* **Change**: `conventions/versioning.md` names `make release-tag` as the way to
  tag where the `Makefile` defines it.

## 2026-10-01

* **Addition**: the 0.1.0 scaffold's notes: [`architecture/`](architecture/index.md)
  (`layering.md`, `output-and-exit-codes.md`), [`auth/`](auth/index.md)
  (`credentials.md`, `oauth-consumer.md`), [`roadmap.md`](roadmap.md),
  [`coverage.md`](coverage.md), [`release/releasing.md`](release/releasing.md)
  and [`python/typer-parameter-objects.md`](python/typer-parameter-objects.md).
* **Change**: `release/pypi-trusted-publishing.md` links the PyPI project page
  of `bitbucket-unofficial-cli`, the distribution name.
* **Initialization**: Initial scaffold (python).
* **Initialization**: Added PyPI Trusted Publishing support (`--publish pypi`).

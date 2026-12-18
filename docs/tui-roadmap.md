---
type: playbook
title: TUI roadmap
description: The product definition of bitbucket tui and the phases that deliver it.
tags: [roadmap, tui]
status: stable
---

# TUI roadmap

`bitbucket tui` is a terminal interface for the daily pull request and
pipeline flow. It replaces two pages of the Bitbucket web UI: the workspace
overview and the pipelines page. It is built with
[Textual](https://textual.textualize.io/) and ships as the optional extra
`tui`, so the plain CLI installs nothing new.

## Product

The first user works in one workspace with dozens of repositories and already
uses a terminal Git client and a terminal editor. The TUI covers what those
tools do not.

| Capability       | What it does                                                                                                         |
| ---------------- | -------------------------------------------------------------------------------------------------------------------- |
| Workspace inbox  | Lists the open pull requests of every repository: the ones that wait for my review and my own, with their state      |
| Inbox filters    | Needs my review, successful builds, all tasks resolved, exclude drafts                                               |
| Review actions   | Approve, request changes and merge. Merge waits for the result                                                       |
| Failed builds    | From a pull request: its pipelines, their steps and the log of a step                                                |
| Comment threads  | A list of threads with author, text and the `file:line` each one points to                                           |
| Tasks            | Create, edit, resolve, reopen and delete the tasks of a pull request                                                 |
| Custom pipelines | Pick a repository, a branch and a custom pipeline, fill its variables, confirm, run it and watch the run             |

Out of scope for now: a diff viewer, opening a comment's `file:line` in an
editor, and a list of pipeline runs that does not start from a pull request.

## Decisions

- **Scope.** The inbox covers the whole workspace. Everything else works on
  one repository at a time.
- **Comment threads.** A thread starts collapsed. It can be expanded only when
  it has replies. The user can create a thread, reply, resolve and reopen any
  thread, and edit or delete only their own comments.
- **Custom pipelines.** The flow is the one of the web UI: repository, branch,
  pipeline, variables, run. The start is a repository picker, not a pull
  request, because a deployment from the main branch has no pull request.
- **Confirmation.** The user types the pipeline's name to run it.
- **Refresh.** The inbox refreshes by itself every hour and on a key. The
  interval is a setting, and each of the two can be turned off.
- **Keys.** Vim style: `j` and `k` move, `/` filters, `?` shows the keys.
- **Scopes.** When the token lacks the scope an action needs, the message names
  the action and the scope.

## How the inbox gets its data

Bitbucket's public API has no query for "pull requests where I am a
reviewer" across a workspace. `GET /workspaces/{workspace}/pullrequests/{user}`
returns only the pull requests the user wrote.

| Path                                                               | Requests per refresh | Time measured            |
| ------------------------------------------------------------------ | -------------------- | ------------------------ |
| `GET /internal/workspaces/{workspace}/pullrequests?q=...`          | 1                    | under 1 s                |
| `GET /repositories/{workspace}/{repo}/pullrequests?q=...` per repo | 1 per repository     | 28 s for 63 repositories |

Both returned the same pull requests in a read-only test on 2026-12-01. The
internal endpoint is not in Bitbucket's specification and can change without
notice. The TUI uses it first and falls back to the per-repository path, with a
notice, when it fails. The base rate limit is 1,000 requests per hour, so the
fallback allows about 16 refreshes per hour in a workspace of that size.

What the internal endpoint supports:

- `q` filters on `state`, `reviewers.uuid`, `author.uuid`, `draft` and
  `task_count`. It rejects `participants.approved`, so "not approved by me yet"
  is filtered in the TUI from the `participants` it returns.
- It ignores the `state` query parameter; the state goes in `q`.
- `source` and `destination` are empty unless `fields` asks for them.
- An item has no build status. That is one more request per pull request:
  `GET /repositories/{workspace}/{repo}/pullrequests/{id}/statuses`.

## Phases

Each phase is one minor release, as
[Versioning](conventions/versioning.md) defines.

| Phase | Delivers                                                                                                                            |
| ----- | ----------------------------------------------------------------------------------------------------------------------------------- |
| 1     | Delivered in `1.4.0`: `bitbucket tui`, the `tui` extra, the inbox, filters, refresh, settings, scope messages                       |
| 2     | Delivered in `1.5.0`: pull request detail, approve, request changes, merge, and the pull request's pipelines                        |
| 3     | Delivered in `1.6.0`: comment threads and tasks                                                                                     |
| 4     | Delivered in `1.7.0`: custom pipelines, repository and branch pickers, variables, confirmation, the run view                        |
| 5     | Delivered in `1.8.0`: gruvbox theme, `_()` strings, panels `[1]`-`[4]` with their focus keys, the status line                       |
| 6     | Delivered in `1.9.0`: inbox in panel `[2]` as To review, Yours and Recently closed sections, filters under `Space f`, `/` as a mode |
| 7     | Delivered in `1.10.0`: panel `[3]` tabs Summary, Threads, Tasks and CI, full screen on Enter, review keys from the list             |
| 8     | Delivered in `1.11.0`: which-key menu on `Space`, the `:` palette, `Ctrl+O` and `Ctrl+I` history, `?` help, the MVP of the redesign |

Phases 5 to 8 replace the screens of phases 1 to 4 one by one; each release
keeps the screens it has not replaced yet working. After the MVP: panel `[4]`
with the recent repositories and their branches and pipelines, projects and
snippets in panel `[1]`, hiding panel `[4]` below 100 columns, and other
languages.

## Constraints

- **Bitbucket is reached through the SDK only**, as [Layering](architecture/layering.md)
  requires. `bitbucket-unofficial-sdk` 1.5.0 calls the internal endpoint as
  `internal_pull_requests`, and `services/pull_requests.py` falls back to the
  per-repository path when it fails.
- **The client stays synchronous.** The TUI calls the synchronous client from
  Textual worker threads. The OAuth token provider renews a token with a
  blocking call, and the SDK rejects a provider that returns a coroutine.
- **Retries.** The TUI's client sets `RetryPolicy(max_retry_after=0)`, so a
  `429` with `Retry-After` comes back at once as `RateLimitError`. The app
  shows the wait and refreshes after it, capped at 300 seconds.
- **Custom pipelines come from the repository.** The list and the variables
  are read from `bitbucket-pipelines.yml` at the chosen branch. The file can
  use YAML anchors, so it needs a YAML parser.
- **A scope message needs the scope.** The SDK turns a 403's `detail` into a
  string, so it gives no scope to read. `services/scopes.py` keeps a table of
  the scope each action needs, API token scope and OAuth permission, and the
  message adds Bitbucket's own text.

## Phase 1 decisions

- **Inbox query.** `state="OPEN" AND (reviewers.uuid="{me}" OR author.uuid="{me}")`,
  with `fields` asking for the destination repository, `participants` and
  `reviewers`. "Needs my review" means a reviewer who has not approved yet,
  read from `participants`.
- **Build status.** The worst state of the pull request's statuses wins:
  `FAILED`, then `STOPPED`, then `INPROGRESS`, else `SUCCESSFUL`; empty when
  there is none.
- **Tasks.** Bitbucket's specification describes `task_count` as the number of
  open tasks, so "all tasks resolved" is `task_count == 0`. It was not checked
  against a live workspace.
- **Keys.** `j`/`k` move, `/` focuses the text filter (repository, title or
  author), `?` shows the keys, `r` refreshes, and `m`, `b`, `t`, `d` toggle
  needs my review, successful builds, tasks resolved and exclude drafts.

## Phase 2 decisions

- **Detail.** Enter on an inbox row opens the pull request: title, branches,
  description, reviewers with their state (`approved`, `changes_requested` or
  `pending`) and the merge checks, above its pipelines.
- **Keys.** `a` approves, `u` withdraws the approval, `c` requests changes,
  `x` withdraws the request, `m` merges, `r` reloads and `escape` goes back.
- **Merge.** `m` asks for the strategy and an optional message, then waits up
  to 60 seconds through the SDK's `merge_and_wait`, which returns at once on
  a `200` and polls the task on a `202`. `bitbucket pr merge --wait` shares
  the same service.
- **Pipelines.** The pipelines API has no pull request filter, so the runs
  shown are the 20 newest of the source branch (`target.branch`). Enter opens
  a run's steps, and Enter on a step its log. The filter was not checked
  against a live workspace.

## Phase 3 decisions

- **Keys.** In the pull request detail, `t` opens its comment threads and `T`
  its tasks. In both, `n` adds, `e` edits, `s` resolves, `u` reopens and `d`
  deletes after the word `delete` is typed; `r` replies to a thread.
- **Threads.** A reply joins the thread of the comment its `parent` chain
  starts from; a reply whose parent is not in the list starts its own. The
  row shows the author, `path:line` (the new line, else the old one) and the
  first line of the text. Enter expands a thread with replies.
- **Ownership.** Edit and delete are offered, in the footer and as keys, only
  on a comment whose author's UUID is the current user's (`GET /user`) and
  that is not deleted.
- **New threads.** `n` adds a general comment; an inline comment needs a file
  and a line the TUI does not show, so `bitbucket pr comment create
  --inline-path` stays the way to add one.

## Phase 4 decisions

- **Keys.** `p` in the inbox starts the flow: a repository, a branch, then a
  custom pipeline, each picked with Enter. On the run, `r` reloads its steps,
  `s` stops it, and Enter on a step shows its log.
- **Parsing.** `bitbucket-pipelines.yml` is read at the branch through the
  SDK and parsed with PyYAML's `safe_load`, which resolves anchors, aliases
  and `<<` merge keys. PyYAML is in the `tui` extra. A pipeline's variables
  are the `variables` item before its steps: `name`, optional `default` and
  optional `allowed-values`, which become a choice list.
- **Confirmation.** The name must match exactly, after trimming spaces. The
  check runs in the service before the request, so a wrong name sends
  nothing.
- **Variables.** The values are sent as plain, not secured, variables.

## Phase 5 decisions

- **Theme.** `gruvbox` is set in `on_mount`; the CSS uses theme variables only
  (`$panel-lighten-2`, `$success`), so the focused panel's green border follows
  the theme.
- **Focus keys.** `1`-`4` focus a panel; `l` and Tab go to the next one, `h`
  and Shift+Tab to the previous one, cyclic 1-2-3-4-1. Typing `h`, `l` or a
  digit in the filter input still types.
- **Tab on pushed screens.** The inbox's `check_action` now lets `focus_next`
  and `focus_previous` through, because the Screen binds Tab to
  `app.focus_next` and the old rule blocked it on every pushed screen (merge
  and variables dialogs included).
- **Panels.** `[1]` holds one entry, "For you"; `[2]` hosts the inbox table and
  its filter input; `[3]` shows title, branches, author, repository and
  reviewers of the highlighted row, from data the inbox already loads
  (`InboxRow` gained `source`, `destination` and `reviewers`, and the query
  also asks for `destination.branch.name`); `[4]` lists the distinct
  repositories of the loaded rows.
- **Status line.** Three segments: the focused panel (`NAV`, `LIST`, `PREVIEW`,
  `REPOS`), the view and the active text filter joined by a separator, and the
  workspace on the right; phase 8 adds its history to the middle segment.
- **Strings.** `tui/i18n.py` exports `_` from the standard library's `gettext`
  with `fallback=True`; the confirmation word `delete` and key names are not
  translated.

## Phase 6 decisions

- **Sections.** TO REVIEW holds the open pull requests that are not mine, YOURS
  the open ones I author, and RECENTLY CLOSED the merged or declined ones, which
  are folded by default. Each header shows the count of rows that pass the
  filters. Columns: `#`, title (with a `draft` prefix), age, `Thr` (comments),
  reviewers and CI. Reviewers show initials, `✓` when approved and `~` when
  changes are requested. CI shows `✓`, `✗`, `…`, `■` or `·`. The repository
  left the table: it is in panel `[3]` and in the search. Age is `Nm`, `Nh`,
  `Nd` or `Nmo` from `updated_on`.
- **Folding.** `za` folds the section under the cursor and leaves the cursor on
  its header. Folds survive refreshes. While a search text is set, folds are
  ignored so that every match shows.
- **Recently closed.** The query is
  `(state="MERGED" OR state="DECLINED") AND (reviewers.uuid=... OR author.uuid=...)`,
  sent through `internal_pull_requests` with `sort="-updated_on"`: the newest
  20, with no build statuses. The SDK needed no change, so its floor stays
  1.5.0. This is the internal route only: when it fails, the section is empty
  and a notice says so. A read-only check on 2026-12-15 showed that the
  internal route honors `sort`: `-updated_on` returned the newest first and
  `updated_on` the oldest first.
- **Search.** `/` is a mode handled before the bindings, so every key types
  (`h`, `l`, `j`, `k`, digits and space) and the focus stays on the table. The
  text matches repository, title and author. Enter keeps the text and returns
  the cursor to the row it was on before `/` if that row is still shown,
  otherwise to the first match. Esc drops the text and returns to that row.
  `n` and `N` move between the shown matches, cyclically, and do nothing
  without a text. Esc outside the mode drops a kept text. `/` pressed in
  another panel focuses `[2]` first. The status line shows `/text i/n`. A click
  on another panel ends the mode and keeps the text, as Enter does.
- **Filters.** `m`, `b`, `t` and `d` no longer work directly, because phase 7
  gives the list `m` for merge and `t` for threads. The filters are now
  `Space f` followed by `m`, `b`, `t` or `d`. Only that prefix exists until the
  which-key menu of phase 8: while a prefix is pending, the status line lists
  the next keys, and a filters line at the top of panel `[2]` shows which
  filters are active. `z` and `Space` swallow the next key when it is not part
  of a sequence.

## Phase 7 decisions

- **Tabs.** Panel `[3]` carries the tabs Summary, Threads, Tasks and CI in its
  title, the active one in bold. `[` and `]` switch them, and `t` and `T` show
  Threads and Tasks while the focus stays in the list. Only the active tab
  loads.
- **Keys.** The review keys work from the list: `a` approves, `u` withdraws the
  approval, `c` requests changes, `x` withdraws the request and `m` merges. In
  Threads, `u` reopens a thread, `s` resolves it, `n` adds one, `r` replies, and
  `e` and `d` edit and delete the user's own comments. In Tasks, `u` reopens a task
  and `n` adds one. Enter expands a thread with replies in Threads, opens the
  steps of a pipeline in CI and does nothing in Tasks. `e`, `s` and `d` do
  nothing outside those two tables, and `r` refreshes the inbox outside Threads.
  In panel `[3]`, `j` and `k` move the focused table or the Summary.
- **Full screen.** Enter on a pull request makes panel `[3]` fill the screen,
  and Enter on a section header does nothing. Esc brings the list back with the
  focus on the same row, and a kept search text stays. `[`, `]` and `t` still
  switch tabs there, and the status line reads `PREVIEW`.
- **Loading.** Each highlight restarts a 0.3 s timer, and only its expiry loads,
  so holding `j` sends nothing until the cursor rests. Loads run in one
  exclusive worker group. A result whose pull request or tab is no longer the
  one shown is dropped. Results are cached per pull request and tab until the
  next inbox reload, so returning to a row costs no request. An error is
  notified, and a rate limit shows the wait without a retry.
- **Safety.** The target of a review or merge key is the pull request the
  preview shows when the key is pressed, and the merge prompt names it. On a
  section header or a RECENTLY CLOSED row the review and merge keys are disabled
  in the footer and send nothing, while the tabs still load. When a refresh
  removes the shown row and moves the cursor, the review keys refuse with "The
  list changed; move the cursor to pick a pull request." until the cursor moves
  or Enter is pressed. After an approval, a request or a withdrawal, the cached
  Summary is dropped and reloads when the Summary tab is shown. After a merge
  the inbox reloads once. Keys that arrive in one batch, as a paste or in a busy
  app, act as when typed one by one (1.11.1): `/` starts the search when it is
  captured, so the next keys type into it; Enter enters full screen on the row
  under the cursor at key time; a filter toggle or a refresh that moves the
  cursor makes the review keys refuse until the cursor moves or Enter is
  pressed; a second Enter or Esc on a prompt does nothing; the selection a
  click on the row under the cursor posts expands only that row, and does
  nothing if the cursor has moved since.
- **Replaced.** `PullRequestScreen`, `ThreadsScreen` and `TasksScreen` are gone:
  their content is now the tabs of panel `[3]`, and the editor base they shared
  moved with them. `StepsScreen`, `LogScreen` and `MergeScreen` stay as pushed
  screens, because the CI tab and the merge key still use them.
- **Not shown.** The inbox has no CI counts and no comment text, so the Summary
  shows CI as its worst state, not as "3/3", and it does not quote the last
  comment.

## Phase 8 decisions

- **Menu.** `Space` opens a which-key menu of the keys the panel with the focus
  runs, read from the same bindings as the keys themselves and redrawn when the
  view changes or a tab finishes loading. It also lists `f` for the
  filters and `Space` for the palette. Its next key
  runs only if it is listed; any other key, Esc included, closes the menu and
  does nothing.
- **Dimmed and absent.** The menu drops keys with no visible binding: `j`, `k`,
  `h`, `l`, `n`, `N`, the digits and Esc. It also drops a key whose
  `check_action` says no: edit and delete on someone else's comment, `u` under
  the thread and task tables, and the list actions in full screen. It dims
  only a key that can be refused for now: review and merge on a header or a
  closed row. Full screen drops `f` from the menu; help also shows the motion
  keys and the `Space f` and `z a` sequences, dimmed in full screen. There
  `Space f` and `z` still swallow the next key and do nothing, so `z a` and
  `Space f m` neither approve nor merge.
- **Help.** `?` opens the Keys table with the keys of the panel with the focus
  and the global ones, each with its group and its action, dimmed where it is
  refused. Its Enter row (Full screen) shows only when the focus is in panel
  `[3]`, so help opened from the list has none. Esc, `?` and `q` close it.
  Textual's own Keys entry is removed from the palette, so there is one help screen.
- **Palette.** `:`, `Ctrl+P` and `Space Space` open Textual's palette with the
  pull requests by number and title, the repositories of the rows, and the
  commands Keys, Run pipeline, Refresh and the filters. Selecting a pull
  request jumps to its row; selecting a repository searches the list for
  its pull requests. It has no Approve or Merge: a review needs the preview of the
  picked row, so those keys stay on the list and in panel `[3]`.
- **History.** A view is the panel with the focus, the preview tab, full
  screen and the pull request shown. A key that moves inside a view only updates
  its entry, so `j` and `k` are not entries and back returns to the row. A
  jump from the palette is one entry; filtering by the repository is one entry
  only when it moves the cursor to another pull request, so Ctrl+O may not undo
  it. The history keeps 50 views and the status line shows `⟲ n/m`. Nothing is
  recorded while the search types or a pushed screen is open.
- **Keys.** `Ctrl+O` goes back and `Ctrl+I` forward. Terminals send Ctrl+I as
  Tab unless they use the kitty keyboard protocol, so `Ctrl+N` goes forward too.
- **Gone.** A view whose pull request a refresh removed comes back on the list,
  not in full screen, with the notice "#N is no longer in the list.". Its review
  keys refuse until the cursor moves, as in phase 7.
- **Esc on pushed screens.** Esc closes a pushed screen such as the repository
  picker, or the merge prompt, and never pops the inbox. The inbox's
  `check_action` lets `pop_screen` through while a screen is pushed, as it
  already did for Tab.

## Redesign decisions

The screens of phases 1 to 4 made it hard to go back between views, and the
text filter held the focus once the cursor left it. The redesign keeps the
layout of the web overview page and takes its keys from LazyGit and LazyVim.

- **Layout.** Four numbered panels that never move: `[1]` navigation, `[2]`
  pull requests, `[3]` the preview of the selected pull request and `[4]`
  recent repositories. A green border marks the panel with the focus. A status
  line shows the panel, the view, the history and the active filter.
- **Focus.** `1` to `4` focus a panel, `h`, `l` and `Tab` move to the next one.
  `[` and `]` switch the tabs of panel `[3]`; Enter shows it full screen and
  `Esc` brings it back.
- **Search.** `/` filters the panel with the focus from the status line, as in
  vim: Enter keeps the filter, `Esc` drops it, and both return to the same row.
  `n` and `N` move between matches. The focus never leaves the panel, so this
  replaces the phase 1 filter input.
- **Actions.** `Space` opens a which-key menu built from the bindings of the
  panel with the focus, so it cannot drift from the real keys. Every action
  also works without it: `a` approves from the list. Sections fold with `za`.
- **Jumps.** `:` and `Space Space` open Textual's command palette with pull
  requests by number, repositories and commands. `Ctrl+O` and `Ctrl+I` go back
  and forward through the views.
- **Theme.** Textual's built-in `gruvbox` theme, with no colors of our own.
- **Language.** English only. Every user-facing string goes through `_()` from
  `gettext`, defined in one module, so a later language is a message catalog
  and no view changes. Keys are not translated.
- **Recently closed.** The inbox query covers open pull requests only. The new
  section needs a second query on `MERGED` and `DECLINED`; if the internal
  endpoint does not support it, it goes into the SDK first.

The refresh settings live in the `[tui]` table of `config.toml`
(`bitbucket config path` prints its location):

```toml
[tui]
refresh_interval = 3600 # seconds between automatic refreshes; 0 turns them off
refresh_key = true      # false turns the refresh key off
```

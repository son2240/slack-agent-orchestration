# Changelog

All notable changes to this project are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-24

First tagged release. It contains the modules below and the fixes from a full
review of the code that was on `main` before it.

### Added

- `gate`: the depth-1 rule, ping-pong detection, caps per sender, per receiver
  and for the whole workspace, a `STOP` kill switch, a pause when no human has
  posted for a while, an `[urgent]` escape hatch to coordinators with its own
  caps, and `off` / `shadow` / `on` modes.
- `post`: posting as a named agent through one shared bot, with an optional
  session identity check and the chain depth attached as Slack message metadata.
- `watch`: a one-shot watcher that wakes an agent by exiting, with thread
  replies, read-gap backfill, offline cover, attachment metadata and code reload.
- `quiet`: keeps watching inside one background task and wakes the agent only
  for actionable events.
- `inbox`: a file inbox, so that one router reads Slack for agents that have no
  token.
- `health`: a read-only status table for every watcher.
- `ledger`: a SQLite task ledger with optimistic concurrency, provider
  assignment, separation of duties, file-scope locks and hash-pinned reports.
- CI on Ubuntu (Python 3.10 to 3.14), Windows and macOS. `python -m pytest -q`
  works from a fresh clone.

### Security

- Posts from other Slack apps that copy an agent's display name are no longer
  trusted. Slack does not reserve metadata event types, so such a post could
  claim depth 0 and wake agents. Only the shared bot's own posts (`bot_id`
  from `auth.test`) can speak for an agent. (8850ff9)
- An empty `humans` list no longer means "everyone in the workspace may
  instruct agents". It is a configuration error. (f02e7a0)
- Depth metadata of `false` is no longer read as depth 0. (cfe7c75)
- Token redaction in inbox files also covers rotating (`xoxe.`) and app-level
  (`xapp-`) tokens, and routed attachments no longer carry Slack's private file
  URLs. (7e459e5)

### Fixed

Watcher

- Replies in a thread whose parent was older than `thread_keep_sec` were
  delivered again every round, which woke a `quiet` agent every 20 seconds.
  (c50fc96)
- Slack sends a typed `->` as `-&gt;`, so human messages addressed with `->`
  never reached an agent outside its home channel. (cfe7c75)
- A short page from Slack could skip a burst without a trace, and the rest of a
  long thread was lost. Read gaps and threads now follow `has_more`. (67ad0d9)
- Network errors crashed the watcher with a traceback and woke `quiet` agents.
  They are now retried quietly. (67ad0d9) HTTP error responses are closed instead
  of holding their connection until garbage collection. (0ed6b9f)
- Replies sent with "also send to channel" were delivered twice. (c50fc96)
- The user-absent pause was reset by messages read late, for example after a
  watcher had been offline. Human activity is now dated by the message.
  (33c7df5)
- Offline cover never matched an unaddressed message in an offline agent's home
  channel. (33c7df5)
- Shadow mode dropped the reason a post would have been held. (33c7df5)
- A local clock running ahead of Slack could skip posts on a watcher's first
  run. (33c7df5)

Inbox

- A record that was already handled could be delivered again by a second router
  or after a router restart. (7e459e5)
- Records were deleted before the receiver's state was saved, so a failed save
  lost them. (7e459e5)

Ledger

- Approval skipped the report check when the report file was missing, or when
  the reviewer worked from another directory. (1d32711)
- A changed report also blocked "request changes", which left the task stuck in
  review. (1d32711)
- Windows drive paths were accepted as file scopes, and scopes that differed
  only in letter case did not conflict. (1d32711)
- Submitting an unreadable report raised a traceback. (1d32711)

Posting, state and command line

- `[urgent]` posts to a coordinator were marked "held: will not wake the
  receiver", although they do wake it. (0a27b4b)
- A malformed state file crashed every other agent's watcher and `post` instead
  of failing closed. Windows sharing violations are retried. (df29562)
- Malformed config fields and invalid JSON raised tracebacks. (f02e7a0)
- I/O and SQLite errors ended in tracebacks with exit code 1, the code for "the
  ledger refused". `quiet` exited 0 on errors, and the ledger file depended on
  the working directory. (05e6e5a)

### Changed

- `SlackClient.history()` and `replies()` return `(messages, has_more)`.
  `SlackError` carries `code` and `transient`.
- A config must list `humans`.
- The ledger's default file is `<state_dir>/ledger.sqlite3`, next to the watcher
  state.
- Approving a task needs its report file. Requesting changes does not.

[0.1.0]: https://github.com/son2240/slack-agent-orchestration/releases/tag/v0.1.0

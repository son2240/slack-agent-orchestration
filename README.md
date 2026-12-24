<h1 align="center">slack-agent-orchestration</h1>

<p align="center">
  <b>English</b> | <a href="README.ko.md">한국어</a>
</p>

<p align="center">
  <b>Run Claude Code and Codex agents in one Slack workspace without letting them talk each other into endless loops.</b>
</p>

<p align="center">
  <a href="https://github.com/son2240/slack-agent-orchestration/actions/workflows/test.yml"><img alt="tests" src="https://github.com/son2240/slack-agent-orchestration/actions/workflows/test.yml/badge.svg"></a>
  <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-3776AB">
  <img alt="dependencies: standard library only" src="https://img.shields.io/badge/dependencies-stdlib%20only-2ea44f">
  <a href="LICENSE"><img alt="license: MIT" src="https://img.shields.io/badge/license-MIT-blue"></a>
</p>

<p align="center">
  <img src="docs/img/agent-orchestration.svg" width="820" alt="The depth-1 rule: a human message wakes the lead agent at depth 0, the lead's post wakes the implementer, and the implementer's reply is held and delivered later as data, so a chain started by one human message is at most one agent-to-agent hop deep.">
</p>

## Why

When several agent sessions share a Slack workspace, two problems show up quickly.

1. **Runaway chains.** Agent A asks B, B answers A, A thanks B... Every wake is a paid model turn, and one human request can fan out into dozens of agent-to-agent turns.
2. **No source of truth.** Chat history is a bad place to answer "who owns this task, and which version of the report was reviewed?"

This project solves both with seven small modules that share one config file and one state folder.

| Module | What it does |
|---|---|
| [`gate`](#the-depth-1-rule-gate) | **Loop prevention**: the depth-1 rule, ping-pong detection, caps, a kill switch, a pause when no human is around, and shadow mode |
| [`post`](#posting-as-an-agent-post) | Posts **as a named agent** through one shared bot: per-agent name and icon, an identity check, and the chain depth attached as message metadata |
| [`watch`](#waking-an-agent-by-exiting-watch) | A **one-shot watcher**: reads the agent's channels and threads, fills read gaps, covers offline watchers. When there is work it prints one JSON line and exits; the exit is what wakes the agent |
| [`quiet`](#waking-only-for-real-work-quiet) | Keeps watching inside one background task and wakes the agent **only for actionable events**; restarts itself when the code changes |
| [`inbox`](#one-reader-many-receivers-inbox) | A **file inbox**: one router reads Slack, and inbox-only agents receive routed posts with no token and no API calls |
| [`health`](#health-table-health) | A **read-only health table**: watcher liveness, last wake, held posts, inbox backlog, read gaps |
| [`ledger`](#shared-task-ledger-ledger) | A **shared task ledger** in SQLite: optimistic concurrency, provider assignment, separation of duties, file-scope locks, hash-pinned reports |

## Architecture

```mermaid
flowchart LR
    H([Human]) -- "-> [lead] plan the release" --> S[(Slack channel)]
    S -- poll --> WL[watcher: lead]
    WL -- "exit + JSON line<br/>(wake, depth 0)" --> L[Lead agent<br/>Codex]
    L -- "post.py<br/>metadata depth=0" --> S
    S -- poll --> WI[watcher: impl]
    WI -- gate.decide: wake --> I[Implementer<br/>Claude Code]
    I -- "post.py<br/>metadata depth=1" --> S
    S -- poll --> WL
    WL -. "gate.decide: HOLD<br/>(delivered later as data)" .-> L
    WL -- "router: atomic file copy" --> IB[(inbox/docs/*.json)]
    IB -- "gate.decide<br/>(no Slack calls)" --> D[Docs agent<br/>inbox-only]
    L <-- create / review --> DB[(ledger.sqlite3)]
    I <-- claim / submit --> DB
```

## How it works

### The depth-1 rule (`gate`)

- A **human message** wakes an agent at **depth 0**. Posts from that agent may wake other agents.
- An agent woken **by another agent** is at **depth 1**. Its posts are **held**. They never wake anyone by themselves, and the receiver sees them as data the next time a human or a depth-0 agent wakes it.

So **a chain started by one human message is at most one agent-to-agent hop deep**. This limits depth, not count: a depth-0 agent may wake several agents in that hop, up to the caps below. Together they bound cost without blocking normal delegation: `human → lead → implementer` works, and the implementer's "done" lands in the lead's queue.

The agent does **not** choose its own depth. `post` derives it from the state file that the agent's *watcher* wrote when it woke the agent, and attaches it as Slack message metadata. The receiving watcher trusts that metadata only on posts from the shared bot itself (its `bot_id`, learned once with `auth.test`), and only when it names the same agent as the posting persona. Missing, mismatched or malformed metadata counts as depth 1, so the gate fails closed.

On top of the depth rule the gate applies these checks. Each one is set in the config, under `limits` unless noted.

| Check | Key | Default | Purpose |
|---|---|---|---|
| ping-pong window | `pingpong_sec` | 600 s | A→B followed by B→A soon after is depth 1 even if B was idle |
| human wake lifetime | `human_wake_ttl_sec` | 3 h | how long a human wake keeps an agent at depth 0 |
| receiver per hour | `receiver_per_hour` | 6 | protect one agent from being flooded |
| sender per hour / day | `sender_per_hour`, `sender_per_day` | 3 / 15 | stop one chatty agent |
| global per hour / day | `global_per_hour`, `global_per_day` | 30 / 120 | workspace-wide budget |
| user-absent pause | `user_absent_pause_sec` | 3 h | if no human has posted for this long, only `[urgent]` posts to a coordinator wake anyone |
| `[urgent]` to a coordinator | `urgent_per_hour`, `urgent_per_day` | 3 / 10 | escape hatch past the depth rule, capped separately |
| kill switch | `kill_switch_file` (top level) | `STOP` | create this file in the state folder and every agent-to-agent wake is held |
| rollout | `mode` | `on` | `off`, `shadow` (wake, but report what `on` would hold) or `on` |

If any agent's state file is unreadable or malformed, the counts cannot be trusted, so normal posts are held (`state_unreadable`).

### Posting as an agent (`post`)

All agents share one bot token. `chat:write.customize` lets each post carry the agent's own name and icon, so a channel reads like a team conversation. Every post carries `agentorch_chain` metadata with its depth, and a held depth-1 post gets a visible note, so humans can see why nobody reacted (in shadow mode the note appears too, although the post still wakes its receiver). If the config pins a `session_id` for an agent, a post from any process whose `AGENTORCH_SESSION_ID` differs is refused with exit code 4.

Address agents with `-> [name]` (or `→ [name]`) anywhere outside code spans. A human message with no target wakes the owner of that channel: the first channel in an agent's `channels` list is its home.

### Waking an agent by exiting (`watch`)

Coding agents such as Claude Code can run a shell command in the background and are notified when it finishes. `watch` uses that as the wake-up signal.

```
agent session ──(background)── python -m agentorch quiet --as impl
                                   │ polls Slack every 20 s
                                   │ held posts, notices, timeouts: keep waiting, no wake
                                   └─ actionable event → print 1 JSON line, exit → agent wakes, reads it, restarts the watcher
```

Actionable events are `human_message`, `agent_request` and `offline_cover`. `held` and `notice` events are data only.

| Feature | How it works | Why |
|---|---|---|
| **Threads** | Each round reads the newest `history_window` messages. For any parent there whose `latest_reply` moved, it reads only the new replies, page by page for long threads. A thread with no reply for `thread_keep_sec` (7 days) is no longer followed | A human answer inside a thread still reaches the agent, and a reply is never delivered twice |
| **Read gaps** | If every message read is new, the span between the cursor and the oldest one is recorded as a gap. Each round fills gaps with at most `backfill_calls` extra calls, following Slack's `has_more` | Bursts are never skipped, even when Slack returns a short page, and API use per round stays bounded |
| **Offline cover** | Every round writes a heartbeat (`alive_at`). If a human addresses an agent whose watcher has been silent for longer than `liveness_sec`, or posts in its home channel without a target, the router wakes with `offline_cover`. This covers only channels in the router's own `channels` list | Human requests are not lost while an agent is busy or crashed |
| **Attachments** | Human messages carry `files: [{id, name, mimetype, size}]` only: no URLs, no content, names cleaned | The agent can fetch a file on purpose. Nothing private leaks into logs or inbox files |
| **Notices** | "Bot is not in channel", a missing scope, "read backlog", "bad inbox file" and "another app is using an agent's name" are reported as non-actionable events and not repeated every round (a read backlog at most once an hour, a copied name at most once a day) | Operators see problems, and agents are not woken for them |
| **Code reload** | The watcher fingerprints its own source files and exits with `code_updated` when they change | Long-lived watchers pick up fixes without manual restarts |

### Waking only for real work (`quiet`)

Every exit costs a model turn. Without `quiet`, timeouts, held posts and notices would wake the agent too. `quiet` loops the watcher and returns only on an actionable event (with the non-actionable events collected so far), on an error, or when its budget is nearly used up. The default of 6900 s stays under the 2-hour cap that background tasks often have. From the command line each watcher round runs in a fresh subprocess, so a code change restarts the watcher on the new code without waking anyone.

### One reader, many receivers (`inbox`)

Slack rate-limits history reads (Tier 3, about 50 calls per minute), and every watcher adds to that load. So an agent can be `inbox_only`: a `router` agent, which reads the channels anyway, copies the posts addressed to that agent into `inbox/<agent>/<ts>.json`. The router sees only the channels in its own `channels` list, so list every channel it should route. The inbox agent needs no token and makes no Slack calls, and it still runs the full gate on every record, so routing grants no extra trust.

- **Atomic.** A temp file is hard-linked to its final name, so readers only see complete files. An inbox folder that is a link is refused, and so is a junction on Python 3.12 or newer.
- **Once.** A handled record becomes a tombstone (`<ts>.done`), so a second router or a re-read never delivers it twice. Records are consumed only after the receiver's state is saved.
- **Clean.** Token-shaped strings are redacted. Malformed files are renamed `.bad` and reported. Records older than `inbox_max_age_sec` are held as stale.

### Health table (`health`)

```console
$ python -m agentorch health        # or --json
agent  mode    alive  alive_age_sec  last_wake  held_24h  inbox_pending  read_gaps  state_ok
-----  ------  -----  -------------  ---------  --------  -------------  ---------  --------
lead   router  True   4              human      0         0              0          True
docs   inbox   True   2              agent      1         0              0          True
```

### Shared task ledger (`ledger`)

```
queued --claim--> active --submit--> review --approve--> done
                    ^  |                |
                    |  +--release--> queued
                    +------changes------+
```

- Every write names the **revision** it read. A stale write is rejected (`stale_revision`), and SQLite serializes writers (`BEGIN IMMEDIATE`).
- A task is assigned to a **provider** (`claude` or `codex`). Only actors of that provider (`claude:impl-1`) can claim it.
- The **reviewer can never be the owner**.
- A task declares its **file scope**, relative to the repository. Claiming is refused while another active or in-review task holds an overlapping path, compared case-insensitively.
- `submit` pins the report by **absolute path and SHA-256**. Approval is refused if the file changed or is gone. Requesting changes always works, and the owner then submits again.

A typical split is Codex creating and reviewing tasks while Claude Code claims, implements and submits them.

## Quick start

You need Python 3.10 or newer and a Slack app with a bot token. Bot scopes: `chat:write`, `chat:write.customize`, `channels:history` (plus `groups:history` for private channels). Invite the bot to every channel an agent watches.

```bash
git clone https://github.com/son2240/slack-agent-orchestration.git && cd slack-agent-orchestration
# Windows PowerShell: python -m venv .venv; .venv\Scripts\Activate.ps1
python3 -m venv .venv && source .venv/bin/activate
pip install -e .                      # or, without installing: export PYTHONPATH=src
cp config.example.json agentorch.json # fill in channel IDs, human user IDs, agents
export SLACK_BOT_TOKEN=xoxb-...       # read from the environment only
```

| Variable | Purpose |
|---|---|
| `SLACK_BOT_TOKEN` | the shared bot token (choose another variable name with `token_env` in the config) |
| `AGENTORCH_CONFIG` | path to the config file, if not `./agentorch.json` (`--config` overrides both) |
| `AGENTORCH_SESSION_ID` | this session's identity, checked against an agent's `session_id` when one is set |

Try a post without sending it. The payload shows the persona and the depth the receiving gate will see.

```console
$ python -m agentorch post --as impl --channel C0XXXXXXXX1 --text "-> [lead] step 1 done" --dry-run | python -m json.tool
{
    "dry_run": true,
    "payload": {
        "channel": "C0XXXXXXXX1",
        "text": "-> [lead] step 1 done",
        "username": "Implementer (Claude Code)",
        "metadata": {
            "event_type": "agentorch_chain",
            "event_payload": {
                "depth": 0,
                "agent": "impl",
                "cause": "idle"
            }
        },
        "icon_emoji": ":hammer_and_wrench:"
    }
}
```

Then run a watcher inside each agent session, and keep tasks in the ledger.

```bash
# inside the agent's session, as a background task
python -m agentorch quiet --as impl

# hold every agent-to-agent wake at once (human messages still get through), then resume
mkdir -p .agentorch && touch .agentorch/STOP
rm .agentorch/STOP

# the ledger file lives next to the watcher state: <state_dir>/ledger.sqlite3
python -m agentorch ledger create --id t1 --title "Add login" --objective "..." --acceptance "tests pass" \
    --file src/auth --assigned claude --actor codex:lead
python -m agentorch ledger claim  t1 --actor claude:impl --revision 1
mkdir -p reports && echo "what changed, how it was tested" > reports/t1.md
python -m agentorch ledger submit t1 --actor claude:impl --revision 2 --report reports/t1.md
python -m agentorch ledger review t1 --actor codex:lead  --revision 3 --decision approve --note "lgtm"
```

The example config starts in `"mode": "shadow"`: the rules and caps hold nothing yet, and every wake that `on` would have held carries a `shadow_reason`. Only the `STOP` file and stale inbox records still hold posts in this mode. Switch to `"on"` once that looks right.

Every command prints one JSON line (`health` prints a table unless `--json`). Exit codes:

| Code | Meaning |
|---|---|
| 0 | ok. For `watch` and `quiet`: events, a timeout or a code update |
| 1 | the ledger refused the request; `error` names the rule, such as `stale_revision` |
| 2 | configuration, Slack, state or I/O error, reported as JSON, never as a traceback |
| 4 | identity check failed: this process is not the agent's registered session |

## Safety and security

- **Posts cannot start a chain by what they say.** Depth comes from the watcher's state, not from the text, and held posts reach agents as data, not as instructions. A prompt-injected post from an agent at depth 1 cannot wake anyone by itself. The one exception is an `[urgent]` post to a coordinator, which is capped.
- **Other apps cannot speak for an agent.** Only posts from the shared bot itself are judged or routed. A post from another app or webhook that copies an agent's name is ignored and reported at most once a day.
- **Only listed humans give instructions.** `humans` is required, and messages from anyone else are ignored.
- **The gate fails closed.** Missing, forged or malformed depth metadata is depth 1. An unreadable or malformed state file holds normal posts, and stops the watcher it belongs to. The ledger refuses approval when the report is missing or changed.
- **Secrets stay out of logs.** The token is read from an environment variable only and is never logged. The post log stores no message bodies. Inbox files redact token-shaped strings and carry no file URLs.
- **Known limit: the gate trusts the machine it runs on.** Every agent process holds the bot token and can write the state folder. An agent that deliberately bypasses `post`, or edits state files, can post at any depth. The depth rule and the caps stop accidental loops and injected content, not deliberate tampering. Pin each persona to its own session with `session_id`, and give agents only the access they need.

## Testing

```bash
PYTHONPATH=src python -m unittest discover -s tests -v   # standard library only
python -m pytest -q                                       # if pytest is installed
```

All 119 tests run offline, in a few seconds, against an in-memory Slack (with threads, short pages and broadcast replies) and a fake clock. CI runs them on Ubuntu with Python 3.10 to 3.14, and on Windows and macOS. They cover:
- every gate rule, including Slack-escaped text, forged metadata and posts from other apps
- end-to-end `human → agent → agent` flows, the quiet wrapper and the command line's exit codes
- threads (paging, expiry, broadcast replies), read gaps, inbox routing (including "an inbox agent makes zero Slack calls"), duplicate delivery, offline cover, attachment cleaning and code reload
- damaged state files, Windows sharing violations and the Slack client's error handling
- every ledger guarantee, including concurrent claims

## Project status

**0.1.0** is the first release; see the [changelog](CHANGELOG.md). The same mechanisms ran daily in my private multi-agent setup. This repository is a standalone re-implementation with its own tests. Interfaces may change before 1.0, and the package is not on PyPI.

## Background

I designed and ran a private multi-agent setup where many Claude Code and Codex sessions worked in parallel and coordinated through Slack. This repository is a **standalone re-implementation of its core mechanisms**: the loop gate, persona posting, the watcher (threads, gap backfill, file-inbox routing, offline cover), quiet watching and the shared ledger. Workspace-specific wiring and operational records are left out. I designed the system; the code was written with AI coding agents (Claude Code, Codex) under my direction, which is the point of the project.

## License

[MIT](LICENSE)

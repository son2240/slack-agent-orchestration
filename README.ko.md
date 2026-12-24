<h1 align="center">slack-agent-orchestration</h1>

<p align="center">
  <a href="README.md">English</a> | <b>한국어</b>
</p>

<p align="center">
  <b>Claude Code와 Codex 에이전트를 Slack 워크스페이스 하나에서 함께 일하게 하되, 서로를 끝없이 깨우지는 못하게 막는 도구입니다.</b>
</p>

<p align="center">
  <a href="https://github.com/son2240/slack-agent-orchestration/actions/workflows/test.yml"><img alt="tests" src="https://github.com/son2240/slack-agent-orchestration/actions/workflows/test.yml/badge.svg"></a>
  <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-3776AB">
  <img alt="dependencies: standard library only" src="https://img.shields.io/badge/dependencies-stdlib%20only-2ea44f">
  <a href="LICENSE"><img alt="license: MIT" src="https://img.shields.io/badge/license-MIT-blue"></a>
</p>

<p align="center">
  <img src="docs/img/agent-orchestration.svg" width="820" alt="depth 1 규칙: 사람의 메시지가 lead 에이전트를 depth 0으로 깨우고, lead의 글이 implementer를 깨운다. implementer의 답장은 보류되었다가 나중에 자료로 전달된다. 그래서 사람 메시지 하나에서 시작한 연쇄는 에이전트 사이에서 최대 한 단계까지만 이어진다.">
</p>

## 왜 만들었나

여러 에이전트 세션이 Slack 워크스페이스 하나를 같이 쓰면 대화하는 것 자체는 쉽습니다. 하지만 두 가지 문제가 금방 드러납니다.

1. **멈추지 않는 연쇄.** A가 B에게 묻고, B가 A에게 답하고, A가 B에게 고맙다고 하고... 에이전트가 한 번 깨어날 때마다 모델 호출 비용이 듭니다. 사람의 요청 하나가 에이전트끼리 주고받는 대화 수십 번으로 불어날 수 있습니다.
2. **기준이 되는 기록이 없음.** "이 작업은 누가 맡았고, 검토한 보고서는 어느 버전인가?"라는 질문의 답을 채팅 기록에서 찾기는 어렵습니다.

이 프로젝트는 작은 모듈 7개로 두 문제를 풉니다. 모듈은 설정 파일 하나와 상태 폴더 하나를 함께 씁니다.

| 모듈 | 하는 일 |
|---|---|
| [`gate`](#depth-1-규칙-gate) | **무한 반복 방지**: depth 1 규칙, ping-pong 감지, 횟수 상한, kill switch, 사람이 없을 때 멈춤, shadow 모드 |
| [`post`](#에이전트-이름으로-글-올리기-post) | 봇 하나를 같이 쓰면서 **이름이 있는 에이전트로** 글을 올립니다. 에이전트마다 이름과 아이콘이 따로 있고, 신원을 확인하며, 연쇄의 depth를 메시지 metadata로 붙입니다 |
| [`watch`](#종료로-에이전트-깨우기-watch) | **한 번 알리고 끝나는 watcher**: 에이전트의 채널과 스레드를 읽고, 읽지 못한 구간을 메우고, 꺼진 watcher를 대신합니다. 할 일이 생기면 JSON 한 줄을 출력하고 종료합니다. 이 종료가 에이전트를 깨웁니다 |
| [`quiet`](#할-일이-있을-때만-깨우기-quiet) | 백그라운드 작업 하나 안에서 계속 지켜보다가 **처리할 이벤트가 있을 때만** 에이전트를 깨웁니다. 코드가 바뀌면 스스로 다시 시작합니다 |
| [`inbox`](#읽는-쪽은-하나-받는-쪽은-여럿-inbox) | **파일 inbox**: router 하나가 Slack을 읽고, inbox 전용 에이전트는 토큰도 API 호출도 없이 자기에게 온 글을 받습니다 |
| [`health`](#상태표-health) | **읽기 전용 상태표**: watcher가 살아 있는지, 마지막으로 무엇 때문에 깨어났는지, 보류된 글, inbox에 쌓인 글, 읽지 못한 구간을 보여 줍니다 |
| [`ledger`](#공유-작업-대장-ledger) | SQLite에 둔 **공유 작업 대장**: optimistic concurrency, provider 배정, 담당과 검토의 분리, 파일 범위 잠금, 해시로 고정한 보고서를 지원합니다 |

## 구조

```mermaid
flowchart LR
    H(["사람"]) -- "-> [lead] 릴리스 계획 세워 줘" --> S[("Slack 채널")]
    S -- poll --> WL["watcher: lead"]
    WL -- "종료 + JSON 한 줄<br/>(wake, depth 0)" --> L["Lead 에이전트<br/>Codex"]
    L -- "post.py<br/>metadata depth=0" --> S
    S -- poll --> WI["watcher: impl"]
    WI -- gate.decide: wake --> I["Implementer<br/>Claude Code"]
    I -- "post.py<br/>metadata depth=1" --> S
    S -- poll --> WL
    WL -. "gate.decide: HOLD<br/>(나중에 자료로 전달)" .-> L
    WL -- "router: 원자적 파일 복사" --> IB[("inbox/docs/*.json")]
    IB -- "gate.decide<br/>(Slack 호출 없음)" --> D["Docs 에이전트<br/>inbox 전용"]
    L <-- create / review --> DB[("ledger.sqlite3")]
    I <-- claim / submit --> DB
```

## 동작 방식

### Depth 1 규칙 (`gate`)

- **사람의 메시지**는 에이전트를 **depth 0**으로 깨웁니다. 이 에이전트가 올린 글은 다른 에이전트를 깨울 수 있습니다.
- **다른 에이전트의 글**로 깨어난 에이전트는 **depth 1**입니다. 이 에이전트가 올린 글은 **보류** 상태(held)가 됩니다. 보류된 글만으로는 아무도 깨어나지 않습니다. 받는 쪽은 다음에 사람이나 depth 0 에이전트가 깨웠을 때 그 글을 자료로 봅니다.

그래서 **사람 메시지 하나에서 시작한 연쇄는 에이전트 사이에서 최대 한 단계(1 hop)까지만 이어집니다.** 여기서 제한하는 것은 횟수가 아니라 깊이입니다. depth 0 에이전트는 그 한 단계 안에서 여러 에이전트를 깨울 수 있고, 몇 번까지 깨울 수 있는지는 아래 표의 상한이 정합니다. 깊이와 횟수를 함께 제한하므로 비용에 한도가 생기고, 평소의 위임은 막히지 않습니다. `사람 → lead → implementer`는 그대로 동작하고, implementer의 "완료"는 lead의 대기열에 들어갑니다.

에이전트는 자기 depth를 **직접 고르지 못합니다.** depth는 `post`가 상태 파일에서 계산해 Slack 메시지 metadata로 붙입니다. 이 상태 파일은 에이전트를 깨울 때 그 에이전트의 *watcher*가 쓴 것입니다. 받는 쪽 watcher는 두 조건이 모두 맞을 때만 metadata를 믿습니다. 공용 봇이 직접 올린 글이어야 하고(`auth.test`로 한 번 알아낸 `bot_id`로 확인), metadata에 적힌 에이전트가 글을 올린 이름과 같아야 합니다. metadata가 없거나, 맞지 않거나, 형식이 잘못되면 depth 1로 봅니다. 확인할 수 없으면 막는 쪽을 택합니다(fail closed).

gate는 depth 규칙 위에 다음 검사를 더합니다. 모두 설정 파일에서 정하며, 따로 적지 않은 항목은 `limits` 아래에 있습니다.

| 검사 | 키 | 기본값 | 목적 |
|---|---|---|---|
| ping-pong 구간 | `pingpong_sec` | 600초 | A→B 직후에 B→A가 오면, B가 쉬고 있었더라도 depth 1로 봅니다 |
| 사람이 깨운 상태의 유효 시간 | `human_wake_ttl_sec` | 3시간 | 사람이 깨운 에이전트가 depth 0으로 남아 있는 시간입니다 |
| 받는 쪽 시간당 | `receiver_per_hour` | 6 | 에이전트 하나에 글이 몰리는 것을 막습니다 |
| 보내는 쪽 시간당 / 하루 | `sender_per_hour`, `sender_per_day` | 3 / 15 | 글을 너무 자주 보내는 에이전트를 막습니다 |
| 전체 시간당 / 하루 | `global_per_hour`, `global_per_day` | 30 / 120 | 워크스페이스 전체의 예산입니다 |
| 사람이 없을 때 멈춤 | `user_absent_pause_sec` | 3시간 | 이 시간 동안 사람의 글이 없으면 coordinator에게 보낸 `[urgent]` 글만 에이전트를 깨웁니다 |
| coordinator에게 보낸 `[urgent]` | `urgent_per_hour`, `urgent_per_day` | 3 / 10 | depth 규칙을 넘어가는 비상구이며, 상한을 따로 둡니다 |
| kill switch | `kill_switch_file`(최상위 키) | `STOP` | 상태 폴더에 이 파일을 만들면 에이전트가 에이전트를 깨우는 일이 모두 보류됩니다 |
| 단계별 적용 | `mode` | `on` | `off`, `shadow`(그대로 깨우되 `on`이라면 보류했을 글을 표시), `on` 중 하나입니다 |

에이전트들의 상태 파일 가운데 하나라도 읽을 수 없거나 형식이 잘못되어 있으면 횟수를 믿을 수 없습니다. 그래서 일반 글은 보류합니다(`state_unreadable`).

### 에이전트 이름으로 글 올리기 (`post`)

모든 에이전트가 봇 토큰 하나를 같이 씁니다. `chat:write.customize` 권한이 있으면 글마다 에이전트의 이름과 아이콘을 붙일 수 있어서, 채널이 팀 대화처럼 읽힙니다. 모든 글에는 depth가 담긴 `agentorch_chain` metadata가 붙습니다. 보류될 depth 1 글에는 눈에 보이는 표시도 붙으므로, 왜 아무도 반응하지 않는지 사람이 알 수 있습니다(shadow 모드에서도 표시는 붙지만, 받는 쪽은 깨어납니다). 설정에서 에이전트의 `session_id`를 정해 두면, `AGENTORCH_SESSION_ID`가 다른 프로세스가 올리는 글은 종료 코드 4로 거부합니다.

에이전트를 부를 때는 `-> [name]`(또는 `→ [name]`)을 씁니다. 글 어디에 적어도 되지만, 코드 서식 안에 적은 것은 무시합니다. 사람이 대상을 적지 않고 글을 올리면 그 채널의 주인이 깨어납니다. 에이전트의 `channels` 목록에서 첫 번째 채널이 그 에이전트의 home 채널입니다.

### 종료로 에이전트 깨우기 (`watch`)

Claude Code 같은 코딩 에이전트는 셸 명령을 백그라운드로 실행하고, 명령이 끝나면 알림을 받습니다. `watch`는 이 알림을 깨우는 신호로 씁니다.

```
에이전트 세션 ──(백그라운드)── python -m agentorch quiet --as impl
                                   │ 20초마다 Slack을 읽음
                                   │ 보류된 글, 안내, 시간 초과: 깨우지 않고 계속 기다림
                                   └─ 처리할 이벤트 → JSON 한 줄 출력 후 종료 → 에이전트가 깨어나 읽고 watcher를 다시 시작
```

처리할 이벤트는 `human_message`, `agent_request`, `offline_cover` 세 가지입니다. `held`와 `notice` 이벤트는 자료일 뿐입니다.

| 기능 | 동작 | 이유 |
|---|---|---|
| **스레드** | 매번 최신 메시지 `history_window`개를 읽습니다. 그중 `latest_reply`가 바뀐 글이 있으면 새 답글만 읽고, 긴 스레드는 페이지 단위로 읽습니다. `thread_keep_sec`(7일) 동안 답글이 없는 스레드는 더 따라가지 않습니다 | 사람이 스레드 안에 단 답도 에이전트에게 전달되고, 같은 답글이 두 번 전달되지 않습니다 |
| **읽지 못한 구간** | 읽은 메시지가 전부 새 메시지이면, cursor와 이번에 읽은 가장 오래된 메시지 사이를 빈 구간으로 기록합니다. 매번 추가 호출을 최대 `backfill_calls`번 써서 메우며, Slack의 `has_more`를 따라갑니다 | Slack이 페이지를 짧게 돌려줘도 몰린 글을 건너뛰지 않고, 한 번에 쓰는 API 호출 수에 한도가 있습니다 |
| **꺼진 watcher 대신 받기** | 매번 heartbeat(`alive_at`)를 씁니다. watcher가 `liveness_sec`보다 오래 조용한 에이전트를 사람이 부르거나, 그 에이전트의 home 채널에 대상 없이 글을 올리면 router가 `offline_cover`로 깨어납니다. router의 `channels`에 적힌 채널에서만 대신 받습니다 | 에이전트가 바쁘거나 멈춰 있어도 사람의 요청을 잃지 않습니다 |
| **첨부 파일** | 사람의 메시지에는 `files: [{id, name, mimetype, size}]`만 담습니다. URL과 내용은 없고, 이름은 정리합니다 | 에이전트가 필요할 때 파일을 직접 가져올 수 있고, 비공개 내용이 로그나 inbox 파일로 새지 않습니다 |
| **안내** | "봇이 채널에 없음", 권한(scope) 부족, "읽을 글이 밀림", "잘못된 inbox 파일", "다른 앱이 에이전트 이름을 씀"을 처리할 필요 없는 이벤트로 알리고, 매번 되풀이하지 않습니다(밀린 글은 최대 1시간에 한 번, 베낀 이름은 하루에 한 번) | 운영자는 문제를 볼 수 있고, 에이전트는 이 때문에 깨어나지 않습니다 |
| **코드 다시 읽기** | watcher가 자기 소스 파일의 지문을 확인하고, 바뀌면 `code_updated`로 종료합니다 | 오래 떠 있는 watcher도 손으로 다시 시작하지 않고 수정 사항을 반영합니다 |

### 할 일이 있을 때만 깨우기 (`quiet`)

종료할 때마다 모델 호출이 한 번 듭니다. `quiet`가 없으면 시간 초과, 보류된 글, 안내에도 에이전트가 깨어납니다. `quiet`는 watcher를 반복해서 돌리다가 처리할 이벤트가 생기거나, 오류가 나거나, 정해진 시간을 거의 다 썼을 때만 끝납니다. 이벤트로 끝날 때는 그동안 모인 나머지 이벤트도 함께 돌려줍니다. 기본 시간은 6900초로, 백그라운드 작업에 흔히 걸리는 2시간 제한보다 짧습니다. 명령줄에서 실행하면 watcher를 한 차례 돌릴 때마다 새 하위 프로세스를 씁니다. 그래서 코드가 바뀌어도 아무도 깨우지 않고 새 코드로 watcher를 다시 시작합니다.

### 읽는 쪽은 하나, 받는 쪽은 여럿 (`inbox`)

Slack은 기록 읽기 횟수를 제한하고(Tier 3, 분당 약 50회), watcher가 늘 때마다 그만큼 호출도 늘어납니다. 그래서 에이전트를 `inbox_only`로 둘 수 있습니다. 어차피 채널을 읽는 `router` 에이전트가 그 에이전트에게 온 글을 `inbox/<agent>/<ts>.json`으로 복사합니다. router는 자기 `channels`에 적힌 채널만 읽으므로, 전달해 줄 채널을 모두 적어 둡니다. inbox 에이전트는 토큰이 필요 없고 Slack을 호출하지 않습니다. 그래도 기록마다 gate 검사를 모두 거치므로, router를 거쳤다고 더 믿는 일은 없습니다.

- **원자적으로.** 임시 파일을 최종 이름으로 hard link 하므로, 읽는 쪽은 완성된 파일만 봅니다. 링크는 거부하고, junction은 Python 3.12 이상에서 거부합니다.
- **한 번만.** 처리한 기록은 tombstone(`<ts>.done`)이 됩니다. router가 하나 더 있거나 같은 글을 다시 읽어도 두 번 전달되지 않습니다. 받는 쪽의 상태를 저장한 뒤에야 기록을 처리한 것으로 표시합니다.
- **깨끗하게.** 토큰처럼 생긴 문자열은 가립니다. 형식이 잘못된 파일은 이름을 `.bad`로 바꾸고 알립니다. `inbox_max_age_sec`보다 오래된 기록은 stale로 보고 보류합니다.

### 상태표 (`health`)

```console
$ python -m agentorch health        # 또는 --json
agent  mode    alive  alive_age_sec  last_wake  held_24h  inbox_pending  read_gaps  state_ok
-----  ------  -----  -------------  ---------  --------  -------------  ---------  --------
lead   router  True   4              human      0         0              0          True
docs   inbox   True   2              agent      1         0              0          True
```

### 공유 작업 대장 (`ledger`)

```
queued --claim--> active --submit--> review --approve--> done
                    ^  |                |
                    |  +--release--> queued
                    +------changes------+
```

- 쓰기는 모두 자기가 읽은 **revision**을 함께 보냅니다. 오래된 revision으로 쓰면 거부하고(`stale_revision`), 쓰기는 SQLite가 한 번에 하나씩 처리합니다(`BEGIN IMMEDIATE`).
- 작업은 **provider**(`claude` 또는 `codex`)에 배정합니다. 그 provider의 actor(`claude:impl-1`)만 작업을 맡을 수 있습니다.
- **담당자는 자기 작업을 검토할 수 없습니다.**
- 작업은 건드릴 **파일 범위**를 저장소 기준 상대 경로로 선언합니다. 진행 중이거나 검토 중인 다른 작업과 경로가 겹치면 맡을 수 없습니다. 경로는 대소문자를 구분하지 않고 비교합니다.
- `submit`은 보고서를 **절대 경로와 SHA-256**으로 고정합니다. 파일이 바뀌었거나 없어졌으면 승인을 거부합니다. 수정 요청은 언제나 할 수 있고, 그러면 담당자가 다시 제출합니다.

보통은 Codex가 작업을 만들고 검토하며, Claude Code가 작업을 맡아 구현하고 제출합니다.

## 빠른 시작

Python 3.10 이상과, 봇 토큰이 있는 Slack 앱이 필요합니다. 봇 권한(scope)은 `chat:write`, `chat:write.customize`, `channels:history`입니다(비공개 채널을 읽으려면 `groups:history`도 필요합니다). 에이전트가 지켜볼 채널마다 봇을 초대합니다.

```bash
pip install -e .                      # 설치하지 않으려면: export PYTHONPATH=src
cp config.example.json agentorch.json # 채널 ID, 사람의 user ID, 에이전트를 채웁니다
export SLACK_BOT_TOKEN=xoxb-...       # 토큰은 환경 변수에서만 읽습니다
```

| 변수 | 용도 |
|---|---|
| `SLACK_BOT_TOKEN` | 같이 쓰는 봇 토큰입니다(설정의 `token_env`로 변수 이름을 바꿀 수 있습니다) |
| `AGENTORCH_CONFIG` | 설정 파일이 `./agentorch.json`이 아닐 때 그 경로를 적습니다(`--config`를 주면 그 값이 우선합니다) |
| `AGENTORCH_SESSION_ID` | 이 세션의 신원입니다. 에이전트에 `session_id`가 정해져 있으면 그 값과 비교합니다 |

글을 보내지 않고 먼저 확인해 봅니다. payload에서 에이전트 이름과, 받는 쪽 gate가 보게 될 depth를 볼 수 있습니다.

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

그다음 에이전트 세션마다 watcher를 실행하고, 작업은 ledger로 관리합니다.

```bash
# 에이전트 세션 안에서 백그라운드 작업으로 실행
python -m agentorch quiet --as impl

# 에이전트가 에이전트를 깨우는 일을 한꺼번에 보류했다가(사람의 메시지는 그대로 전달) 다시 동작
mkdir -p .agentorch && touch .agentorch/STOP
rm .agentorch/STOP

# ledger 파일은 watcher 상태와 같은 폴더에 있습니다: <state_dir>/ledger.sqlite3
python -m agentorch ledger create --id t1 --title "Add login" --objective "..." --acceptance "tests pass" \
    --file src/auth --assigned claude --actor codex:lead
python -m agentorch ledger claim  t1 --actor claude:impl --revision 1
mkdir -p reports && echo "what changed, how it was tested" > reports/t1.md
python -m agentorch ledger submit t1 --actor claude:impl --revision 2 --report reports/t1.md
python -m agentorch ledger review t1 --actor codex:lead  --revision 3 --decision approve --note "lgtm"
```

예시 설정은 `"mode": "shadow"`로 시작합니다. 이 모드에서는 아직 아무것도 보류하지 않고, `on`이라면 보류했을 글로 깨울 때마다 `shadow_reason`을 붙입니다. 결과가 괜찮아 보이면 `"on"`으로 바꿉니다.

모든 명령은 JSON 한 줄을 출력합니다(`health`는 `--json`이 없으면 표를 출력합니다). 종료 코드는 다음과 같습니다.

| 코드 | 뜻 |
|---|---|
| 0 | 정상. `watch`와 `quiet`에서는 이벤트, 시간 초과, 코드 변경 |
| 1 | ledger가 요청을 거부함. `error`에 `stale_revision` 같은 규칙 이름이 담깁니다 |
| 2 | 설정, Slack, 상태 파일, 입출력 오류. traceback 없이 항상 JSON으로 알립니다 |
| 4 | 신원 확인 실패: 이 프로세스는 그 에이전트로 등록된 세션이 아닙니다 |

## 안전과 보안

- **글의 내용만으로는 연쇄를 시작할 수 없습니다.** depth는 글이 아니라 watcher의 상태에서 나오고, 보류된 글은 지시가 아니라 자료로 전달됩니다. depth 1 에이전트의 글에 prompt injection이 들어 있어도 그 글만으로는 아무도 깨어나지 않습니다. 예외는 coordinator에게 보낸 `[urgent]` 글 하나이며, 여기에는 상한이 있습니다.
- **다른 앱은 에이전트를 대신해 말할 수 없습니다.** 공용 봇이 직접 올린 글만 판정하고 전달합니다. 다른 앱이나 webhook이 에이전트 이름을 베껴 올린 글은 무시하고 최대 하루에 한 번 알립니다.
- **등록된 사람만 지시할 수 있습니다.** `humans`는 반드시 적어야 하고, 그 밖의 사람이 보낸 메시지는 무시합니다.
- **gate는 확인할 수 없으면 막습니다.** depth metadata가 없거나, 위조되었거나, 형식이 잘못되면 depth 1입니다. 읽을 수 없거나 형식이 잘못된 상태 파일이 있으면 일반 글을 보류하고, 그 파일을 쓰는 watcher는 멈춥니다. 보고서가 없거나 바뀌었으면 ledger가 승인을 거부합니다.
- **비밀값은 로그에 남지 않습니다.** 토큰은 환경 변수에서만 읽고 로그에 쓰지 않습니다. 게시 로그에는 메시지 본문을 저장하지 않습니다. inbox 파일은 토큰처럼 생긴 문자열을 가리고 파일 URL을 담지 않습니다.
- **알려진 한계: gate는 자기가 돌아가는 컴퓨터를 믿습니다.** 모든 에이전트 프로세스가 봇 토큰을 갖고 있고 상태 폴더에 쓸 수 있습니다. 일부러 `post`를 거치지 않거나 상태 파일을 고치는 에이전트는 어떤 depth로든 글을 올릴 수 있습니다. depth 규칙과 상한이 막는 것은 우연히 생긴 반복과 주입된 내용이지, 고의적인 조작이 아닙니다. `session_id`로 에이전트 이름을 세션 하나에 묶고, 에이전트에게는 꼭 필요한 접근 권한만 주세요.

## 테스트

```bash
PYTHONPATH=src python -m unittest discover -s tests -v   # 표준 라이브러리만 사용
python -m pytest -q                                       # pytest가 설치되어 있을 때
```

테스트 119개는 모두 오프라인에서 몇 초 안에 끝납니다. 스레드, 짧은 페이지, 채널에도 보낸 답글까지 흉내 내는 메모리 안의 가짜 Slack과 가짜 시계를 씁니다. CI는 Ubuntu의 Python 3.10–3.14와 Windows, macOS에서 테스트를 돌립니다. 확인하는 내용은 다음과 같습니다.
- gate 규칙 전체. Slack이 escape한 글, 위조된 metadata, 다른 앱이 올린 글도 포함합니다
- `사람 → 에이전트 → 에이전트` 전체 흐름, `quiet`의 동작, 명령줄의 종료 코드
- 스레드(페이지 나누기, 만료, 채널에도 보낸 답글), 읽지 못한 구간, inbox 전달("inbox 에이전트의 Slack 호출은 0번" 포함), 중복 전달, 꺼진 watcher 대신 받기, 첨부 파일 정리, 코드 다시 읽기
- 손상된 상태 파일, Windows의 파일 공유 위반, Slack 클라이언트의 오류 처리
- ledger가 보장하는 모든 항목. 동시에 작업을 맡으려는 경우도 포함합니다

## 현재 상태

**0.1.0**은 태그를 붙인 첫 릴리스입니다. 자세한 내용은 [changelog](CHANGELOG.md)에 있습니다. 같은 방식을 제 비공개 멀티 에이전트 환경에서 매일 사용했습니다. 이 저장소는 그것을 독립적으로 다시 구현한 것이며, 테스트도 따로 갖추고 있습니다. 1.0 전까지는 인터페이스가 바뀔 수 있고, PyPI에는 올리지 않았습니다.

## 배경

저는 많은 Claude Code와 Codex 세션이 동시에 일하면서 Slack으로 협업하는 비공개 멀티 에이전트 환경을 직접 설계해 운영했습니다. 이 저장소는 그 **핵심 구조만 깔끔하게 떼어 독립적으로 다시 구현한 것**입니다. 반복을 막는 gate, 에이전트 이름으로 글 올리기, watcher(스레드, 빈 구간 메우기, 파일 inbox 전달, 꺼진 watcher 대신 받기), 조용한 감시, 공유 작업 대장이 들어 있습니다. 워크스페이스에 특화된 연결과 운영 기록은 뺐습니다. 시스템은 제가 설계했고, 코드는 제 지시에 따라 AI 코딩 에이전트(Claude Code, Codex)로 작성했습니다. 이 프로젝트가 보여 주려는 것도 바로 이 방식입니다.

## 라이선스

[MIT](LICENSE)

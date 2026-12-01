# Architecture

How the pieces of this repo connect: what runs, who starts it, how configuration reaches it, and where each hard rule (AGENTS.md, which CLAUDE.md imports for Claude Code) is enforced. Read this before scanning the code. It is a map, not a replacement for the code: when it and the code disagree, the code wins, and this file gets fixed in the same change.

## What runs (local mode)

```mermaid
flowchart LR
  subgraph clients["Clients on this Mac"]
    browser["Browser"]
    xchat["Xcode chat provider<br/>plain chat, no tools"]
    asprov["Android Studio<br/>model provider"]
    agents["acp-bridge agents<br/>Xcode, Android Studio, VS Code<br/>bin/acp-bridge + editors/acp/*.toml"]
  end
  subgraph stack["Loopback only: 127.0.0.1, gateway also ::1"]
    webui["Open WebUI :3000<br/>.venv/openwebui, data/openwebui"]
    gw["Inference gateway :8787<br/>services/gateway.py"]
    tts["Speech service :8788<br/>services/tts.py, Pocket TTS"]
    brave["Brave MCP server :8765<br/>build/brave-mcp"]
    ollama["Ollama :11434<br/>coder-local, nomic-embed-text"]
  end
  xcodemcp["Xcode mcpbridge<br/>docs search, diagnostics, builds"]
  braveapi[("Brave Search API<br/>the only runtime egress")]

  browser --> webui
  webui -->|"chat + RAG embeddings<br/>service key + user id header"| gw
  webui -->|"spoken replies<br/>service key"| tts
  webui -->|"Brave Search tool, MCP"| brave
  xchat --> gw
  asprov --> gw
  agents -->|"jobs API, LLM_QUEUE=1"| gw
  agents -->|"guarded web_search"| brave
  agents -.->|"stdio MCP, Xcode agent only"| xcodemcp
  gw -->|"OpenAI-compatible /v1"| ollama
  brave --> braveapi
```

Every chat and embedding call goes through the gateway: Open WebUI has its Ollama connection turned off (`ENABLE_OLLAMA_API=false`) and reaches the gateway as an OpenAI endpoint. Voice is the exception. Open WebUI's voice input runs faster-whisper inside its own process, reading the pinned model from `data/whisper/`. Spoken replies come from the speech service, which Open WebUI calls as an OpenAI-style speech server; it runs Pocket TTS on the CPU from the pinned files in `data/tts/`, loading the model on the first reply read aloud.

## What runs (server mode)

```mermaid
flowchart LR
  subgraph team["Team Macs"]
    tb["Browser"]
    tide["IDEs and acp-bridge agents<br/>LLM_API_KEY = personal Open WebUI key"]
  end
  subgraph box["Shared server, all services on loopback"]
    proxy["TLS reverse proxy :443<br/>Caddy example in docs/server.md"]
    webui2["Open WebUI :3000"]
    gw2["Gateway :8787"]
    tts2["Speech service :8788"]
    brave2["Brave MCP :8765"]
    ollama2["Ollama<br/>coder-server on llama3.3:70b"]
  end
  tb -->|"HTTPS to SERVER_HOST"| proxy
  tide -->|"HTTPS to SERVER_HOST/v1"| proxy
  proxy -->|"/v1/*"| gw2
  proxy -->|"all other paths"| webui2
  webui2 --> gw2
  webui2 --> tts2
  gw2 -->|"check personal key<br/>GET /api/v1/users/user/status"| webui2
  webui2 --> brave2
  gw2 --> ollama2
```

Differences from local mode: `MODE=server` selects `Modelfile.server`; the gateway requires a personal Open WebUI API key (local mode accepts any caller as user `local`); `stack.sh` adds API keys, user status, audit logs, 12-hour logins, 15-character passwords and HTTPS-only cookies (overridable in `.env`, see docs/compliance.md); the gateway's audit log defaults on. The agents' `web_search` points at the Brave server on the developer's own Mac, so in server mode they normally have none. `server-test/` runs this layout in a Debian container on a Mac (Caddy on https://localhost:8443/, Ollama on the Mac through socat, `server-test/Modelfile.server` on `llama3.1:8b`).

## Components

| Component | Code / install | Started by | Listens on | State | Logs |
|---|---|---|---|---|---|
| Ollama | system app or service, not managed here | the user (app, `ollama serve`, systemd) | 127.0.0.1:11434 | `~/.ollama` | Ollama's own |
| Inference gateway | `services/gateway.py` + `services/config.py`, run by Open WebUI's venv Python (FastAPI, httpx, uvicorn come from there) | `stack.sh` `start_inference` | 127.0.0.1 and ::1, `GATEWAY_PORT` (8787) | in memory only | `logs/gateway.log`, `logs/gateway-audit.log` |
| Open WebUI | `open-webui==$OPEN_WEBUI_VERSION` in `.venv/openwebui`, installed by uv without rapidocr | `stack.sh` `start_openwebui` (all its env flags are set there) | 127.0.0.1, `WEBUI_PORT` (3000) | `data/openwebui/` (webui.db, cache, audit.log) | `logs/openwebui.log` |
| Speech service | `services/tts.py` + `pocket-tts==$POCKET_TTS_VERSION`, installed in Open WebUI's venv with Open WebUI; model and voices in `data/tts/pocket-tts/` | `stack.sh` `start_tts`, once setup has installed both; `env -i` with only its variables (service key, port, `TTS_DIR`, `HF_HUB_OFFLINE=1`) | 127.0.0.1, `TTS_PORT` (8788) | the model in memory from the first spoken reply (about 1 GB) | `logs/tts.log` (no reply text) |
| Brave MCP server | `build/brave-mcp/`, `npm ci` from `services/brave-mcp/package-lock.json` | `stack.sh` `start_brave`, only with `BRAVE_API_KEY`; `env -i` with just its key, cwd `build/brave-mcp` | 127.0.0.1, `BRAVE_MCP_PORT` (8765) | none | `logs/brave-mcp.log` |
| acp-bridge | `bin/acp-bridge`, built from the pinned tag + `editors/acp/acp-bridge.patch` + `queue.patch` + `speed.patch` | the IDE, over stdio | nothing (stdio) | `data/acp-bridge/`, `-android/`, `-vscode/` (sessions, 30-day retention; `allowed-commands.json`) | stderr, kept by the IDE |
| Code search | `scripts/code-search`, stdlib Python; embeds with `nomic-embed-text` on Ollama | the Xcode agent through its `bash` tool (prompt line in `editors/acp/config.toml`; acp-bridge puts `scripts/` on its PATH); the user once per project with `--index` | nothing (CLI) | `data/code-index/<hash of project path>/` (vectors and line ranges only, no code text; 0700/0600) | none |
| Voice cleanup | `services/voice_cleanup.py` | stored in Open WebUI's DB by `stack.sh`; runs inside Open WebUI as an event function (voice recordings once transcribed, saved spoken replies a minute after they play) | n/a | n/a | `logs/openwebui.log` |

The agent in each IDE is the same binary with a different config: `editors/acp/config.toml` (Xcode), `config.android.toml`, `config.vscode.toml`. Endpoint, model and key come from env vars entered in the IDE (`LLM_BASE_URL`, `LLM_MODEL`, `LLM_MODEL_CONTEXT`, `LLM_QUEUE`, `LLM_TIMEOUT`, `LLM_API_KEY` in server mode), which `setup.sh --editors` prints; the TOML files are identical in both modes. `acp-bridge.patch` adds the build-and-fix loop, Xcode tools, the guarded Brave `web_search`, history trimming, loop guards, saved sessions, images, and asking before each `bash` command (ACP `session/request_permission`: Allow / Always allow a saved prefix / Deny); `queue.patch` adds the gateway's jobs transport (idempotency key, polling, `DELETE` to cancel). Details: docs/editors.md.

## How configuration flows

```mermaid
flowchart TD
  env[".env<br/>MODE, ports, keys, optional overrides"]
  scripts["setup.sh, stack.sh, doctor.sh"]
  runtime["scripts/runtime.sh<br/>version pins, Whisper and Pocket TTS pins and hashes"]
  config["services/config.py<br/>validation, defaults, fixed constants"]
  modelfile["Modelfile.local or Modelfile.server<br/>FROM base model, num_ctx"]
  lock["services/brave-mcp/package-lock.json<br/>Brave pin"]
  prompt["prompts/system.md"]
  gw["services/gateway.py"]

  env -->|"sourced with set -a"| scripts
  scripts -->|"source"| runtime
  runtime -->|"runs python3 config.py, evals its exports"| config
  modelfile -->|"num_ctx"| config
  config -->|"CHAT_MODEL, GATEWAY_BASE_URL, TTS_BASE_URL, MODEL_CONTEXT,<br/>EDITOR_TIMEOUT_MS, Ollama memory vars, hosts, embed and speech models"| scripts
  lock --> scripts
  scripts -->|"stack.sh starts it with that environment"| gw
  config -->|"Settings.read"| gw
  prompt -->|"prepended to every chat request"| gw
```

- `.env` holds only per-machine settings and secrets. Every tuning setting has its default in `services/config.py` (or `stack.sh` for `BRAVE_MCP_ENABLED_TOOLS` and the server-mode Open WebUI defaults); `.env.example` lists them commented out.
- Version pins are tracked files: `OPEN_WEBUI_VERSION`, `ACP_BRIDGE_VERSION`/`ACP_BRIDGE_COMMIT`, the Whisper revision and hashes, and `POCKET_TTS_VERSION` with the Pocket TTS revision and hashes in `scripts/runtime.sh`, Brave in its lockfile. Values the hard rules fix (`WEBUI_HOST`, `BRAVE_MCP_HOST` = 127.0.0.1, `EMBED_MODEL` = nomic-embed-text) are constants in `config.py`, which refuses any other value an old `.env` still has. `TTS_MODEL` (pocket-tts) and `TTS_VOICE` (alba, the voice Open WebUI uses until a user picks another in Settings > Audio) are constants there too.
- `MODE` picks `Modelfile.$MODE`, so `coder-$MODE` and its `num_ctx` (`MODEL_CONTEXT`, also reported as `context_length` by `/v1/models` and printed as `LLM_MODEL_CONTEXT` for the IDEs). `EDITOR_TIMEOUT_MS` = queue wait + inference timeout + 60 s, used for Open WebUI's `AIOHTTP_CLIENT_TIMEOUT` and the agents' `LLM_TIMEOUT`.
- Open WebUI runs with `ENABLE_PERSISTENT_CONFIG=false`, so env vars win at every start. Two settings it keeps only in its DB (the chat model's tools: Brave on, built-in tools off; the voice cleanup function) are written by `stack.sh` `set_webui_defaults` through Open WebUI's own Python models API.
- `stack.sh up` stores a hash of `.env` in `run/stack.env.sha256` and refuses to start again while the gateway runs with a different `.env`.

## A chat request through the gateway

```mermaid
sequenceDiagram
  participant C as Client
  participant G as Gateway
  participant W as Open WebUI
  participant O as Ollama
  C->>G: POST /v1/chat/completions or /v1/jobs
  alt bearer is GATEWAY_SERVICE_KEY
    G->>G: user from x-openwebui-user-id header
  else MODE=local
    G->>G: user is "local"
  else MODE=server
    G->>W: GET /api/v1/users/user/status with the personal key
    W-->>G: account id and role
  end
  G->>G: parse - model must be coder-MODE, known fields only, inline PNG/JPEG/WebP only, non-Brave web search tools removed
  G->>G: Queue.submit - 429 past QUEUE_PER_USER, QUEUE_WAITING or QUEUE_MAX_JOBS
  G->>G: scheduler - round-robin across users, QUEUE_ACTIVE at a time
  G->>O: system prompt and date prepended, model forced to coder-MODE
  O-->>G: SSE stream or JSON
  G-->>C: SSE with keepalive comments, or JSON, or job status for GET /v1/jobs/id
  G->>G: finish - request body dropped, one audit line with metadata only
```

Endpoints: `GET /health` (no auth; backend, model, queue counts), `GET /v1/models`, `POST /v1/chat/completions`, `POST /v1/embeddings` (nomic-embed-text only; queued like chat, no system prompt), `POST|GET|DELETE /v1/jobs[/{id}]` (non-streaming chat for acp-bridge; results kept `QUEUE_RETENTION_SECONDS`). A job is streamed from Ollama and put back together as the same JSON a non-streamed request returns; while it runs, its status carries `progress`, the last 6,000 characters of the reply's reasoning and text written so far. acp-bridge checks it on every poll, cancels the job when the reasoning repeats itself, and shows the new reasoning in the IDE as it comes in. Standard requests are cancelled when the client disconnects. Nothing is written to disk except the optional audit log.

## The three scripts

**`setup.sh [--editors]`** (idempotent; numbered as in the script): makes `.env` owner-only, then checks before any download that `--editors` can build acp-bridge (patches present, cargo installed), that uv is installed and has `--excludes`, and, with a Brave key, that Node is installed → 1 Ollama installed and reachable → 2 Ollama Cloud off (`~/.ollama/server.json`; on Linux `OLLAMA_NO_CLOUD=1`, printed with the systemd lines below) → 2b Ollama memory settings (`launchctl setenv` + `~/Library/LaunchAgents/local-ai-harness.ollama-env.plist`; prints systemd lines on Linux) → 3 base model from the Modelfile's `FROM` (allowlist checked), `ollama create coder-$MODE` when `run/model-$MODE.sha256` differs, `nomic-embed-text` → 5 Open WebUI venv (rebuilt when the pin changes; rapidocr excluded; `pocket-tts` resolved together with `open-webui`; Silero VAD deleted) → 5b Whisper download, verified against the hashes → 5c Pocket TTS download (model, tokenizer, 19 voices), verified the same way → 5d Brave `npm ci` (stamp `build/brave-mcp/.stamp`) → 6 generates `WEBUI_SECRET_KEY` and `GATEWAY_SERVICE_KEY` into `.env` → 7 owner-only `data/ run/ logs/ .env` → 8 `--editors`: prints IDE registrations, builds `bin/acp-bridge` when `bin/acp-bridge.stamp` doesn't match → 9 `build/sbom.cdx.json` (`scripts/sbom.py`, rewritten only on change).

**`stack.sh up|down|status`**: `up` = refuse if `.env` changed while running → gateway → speech service (skipped, and Open WebUI left on the browser's voices, until setup has installed Pocket TTS) → Open WebUI → Brave → `set_webui_defaults` → save the `.env` hash. `up` (before Open WebUI starts) and `down` (once it has stopped) empty its voice folders: recordings and saved spoken replies. PIDs in `run/*.pid`. Never starts or stops Ollama.

**`doctor.sh`**: read-only PASS/FAIL/WARN/SKIP checks of everything above, run against the live stack (one real chat completion through the gateway). The check functions are listed at the bottom of the script in run order.

`scripts/install-homebrew.sh` is a copy of Homebrew's official installer (NOTICE), offered in the README's prerequisites; nothing else calls it.

## Hard rules: where each is enforced

| Rule | In code | Checked by `doctor.sh` |
|---|---|---|
| 1 Model allowlist | `setup.sh` refuses a Modelfile `FROM` off the list; gateway accepts only `coder-$MODE` and `nomic-embed-text`; `EMBED_MODEL` constant in `config.py`; rapidocr never installed, Silero VAD deleted; Whisper and Pocket TTS (without voice cloning, only CC0 and CC BY voices) pinned by hash in `runtime.sh`; `TTS_MODEL` constant in `config.py`, the only model `services/tts.py` serves | `check_allowlist` (`ALLOWLIST` array), `check_webui_ocr_models`, `check_webui_vad_model`, `check_whisper_model`, `check_tts_model` (also no unpinned voices) |
| 2 Nothing reports out | Open WebUI privacy env flags in `stack.sh` `start_openwebui`; Ollama Cloud off (setup step 2); Brave runs from `build/` with `node`, never `npx`; gateway's httpx clients use `trust_env=False`; the speech service loads Pocket TTS from a config pointed at local files (`local_config` refuses any remote path left in it), started with `env -i` and `HF_HUB_OFFLINE=1`; VS Code settings printed with telemetry and traffic logging off, and ACP Client's 11 built-in cloud agents (Qwen Code among them) set to `null` so they can't start | `check_privacy_env`, `check_ollama`, `check_tts`, `check_event_webhooks` (Open WebUI events carry spoken reply text), `check_brave`, `check_user_audio_settings` and `check_mac_analytics` (advisory) |
| 3 No source code in searches | `prompts/system.md` prepended by the gateway to every chat; gateway strips non-Brave web search tools (`foreign_web_search`); acp-bridge's query guard (`src/websearch.rs` via the patch) | none (unit tests in `tests/test_gateway.py`) |
| 4 Loopback only | `config.py` `loopback_url` and `LOOPBACK`; gateway `loopback_sockets`; `services/tts.py` binds `LOOPBACK`; `stack.sh` passes `--host 127.0.0.1` to Open WebUI and Brave | `check_localhost_binding`, `check_acp_web_search_url` |
| 5 Secrets only in `.env` | keys generated into `.env` (mode 600); Brave gets only its own key; editor configs carry no keys | `check_env_not_tracked`, `check_private_files`, `check_continue_retired` |

Rules 6 to 8 are about how work is done here, not code.

## Files

| Path | Role | Used by |
|---|---|---|
| `.env` / `.env.example` | per-machine settings and secrets / template with every setting | all three scripts, then the gateway via its environment |
| `Modelfile.local`, `Modelfile.server` | `coder-$MODE`: base model and `num_ctx` | `setup.sh` (`ollama create`), `config.py` (`model_context`) |
| `prompts/system.md` | system prompt for every chat | gateway (`Queue.prompt`) |
| `services/config.py` | the one configuration boundary: validation, defaults, constants, shell exports | `runtime.sh`, gateway, tests |
| `services/gateway.py` | auth, request filtering, fair queue, jobs API, audit log | `stack.sh` (`python -m services.gateway`) |
| `services/tts.py` | speech service: Open WebUI's `/v1/audio/speech`, `/voices` and `/models` on Pocket TTS, service key, local files only | `stack.sh` (`python -m services.tts`) |
| `services/voice_cleanup.py` | Open WebUI event function deleting voice recordings and saved spoken replies | `stack.sh` stores it in Open WebUI's DB |
| `services/brave-mcp/package*.json` | Brave MCP server pin | `setup.sh` (`npm ci`), `doctor.sh` |
| `scripts/runtime.sh` | sourced after `.env`: config.py exports, version pins, Whisper and Pocket TTS pins | all three scripts |
| `scripts/code-search` | search a project by meaning; refreshes changed files on each search (up to 300 chunks, else asks for `--index`) | the Xcode agent (`bash`), the user |
| `scripts/sbom.py` | CycloneDX SBOM of what is installed | `setup.sh` step 9 |
| `editors/acp/*.toml` | acp-bridge config per IDE (prompt, guards, MCP policy, Brave URL, persistence, `[permissions]`) | acp-bridge at runtime; `doctor.sh` loads each |
| `editors/acp/*.patch` | our changes to upstream acp-bridge, applied in order on the pinned tag | `setup.sh --editors` (`git apply`); no script regenerates them |
| `tests/` | gateway, speech service, config and voice cleanup unit tests; simulated inference and speech, no models | `.venv/openwebui/bin/python -m unittest discover -s tests`; CI |
| `.github/workflows/test.yml` | CI on each push and pull request: the unit tests with the gateway's dependencies at Open WebUI's versions, `bash -n` of the scripts, Python syntax | GitHub Actions (standard runner, free for public repositories) |
| `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `.github/ISSUE_TEMPLATE/`, `.github/pull_request_template.md` | how to contribute; Contributor Covenant 2.1; bug, feature and model request forms and the private security-report link; pull request checklist of the hard rules | GitHub, which shows them to people opening issues and pull requests |
| `server-test/` | `MODE=server` in Docker on a Mac: Dockerfile, compose, `boot.sh`, Caddyfile, 8B Modelfile | `docker compose` (docs/server.md) |
| `docs/` | `editors.md` IDE setup, the shared agent, its test record and open checks, `privacy.md` egress findings and verified env vars, `server.md` deployment and settings reference, `compliance.md`, `comparison.md`, this file | people and agents |

State on disk (gitignored): `.venv/openwebui`, `data/` (openwebui, whisper, tts, acp-bridge*), `logs/`, `run/` (pids, `.env` hash, Modelfile hash), `build/` (brave-mcp, acp-bridge source and cargo output, SBOM), `bin/` (acp-bridge + stamp). Outside the repo: `~/.ollama/server.json`, the LaunchAgent plist and `launchctl` env, `~/.cargo/registry`, `~/Library/Caches/acp-bridge/DerivedData`.

## Where to make common changes

| Change | Edit | Also update |
|---|---|---|
| Upgrade Open WebUI | `OPEN_WEBUI_VERSION` in `runtime.sh` | re-verify `stack.sh` env flags and `set_webui_defaults` against the new version (rule 7), including the speech request `services/tts.py` answers and the speech cache `voice_cleanup.py` empties; record it in docs/privacy.md; the gateway's dependency versions in `.github/workflows/test.yml` |
| Upgrade Pocket TTS | `POCKET_TTS_VERSION` in `runtime.sh`; `TTS_REVISION` and `TTS_SHA256` if its files change | re-check `local_config` against the new `english.yaml` and that it still resolves with Open WebUI's dependencies (rule 7); record it in docs/privacy.md |
| Upgrade acp-bridge | `ACP_BRIDGE_VERSION` + `ACP_BRIDGE_COMMIT` in `runtime.sh` | both patches must still apply on the new tag |
| Upgrade Brave MCP server | `services/brave-mcp/package.json` and its lockfile together | `check_brave`'s `/ping` comment names the version it was read in |
| Change a chat model or context | `Modelfile.$MODE` | a new base model must be allowlisted: AGENTS.md rule 1, `setup.sh` `case`, `doctor.sh` `ALLOWLIST` (needs approval) |
| Add a tunable setting | `Settings.read` in `config.py` (default there), `shell()` if scripts need it | commented line in `.env.example`, row in docs/server.md's configuration reference, `ConfigTests` |
| Add an Open WebUI env flag | `stack.sh` `start_openwebui` | privacy flags: `check_privacy_env` list and docs/privacy.md's table |
| Gateway behavior | `services/gateway.py` | `tests/test_gateway.py` |
| A new check | a `check_*` function in `doctor.sh` | add the call to the list at the bottom |

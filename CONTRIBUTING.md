# Contributing

This repository holds setup scripts and configuration around Ollama, Open WebUI and the IDE agents, so a change usually touches `scripts/`, `services/`, `editors/acp/` or `docs/`. Everyone taking part follows the [code of conduct](CODE_OF_CONDUCT.md). Report security problems privately, as [SECURITY.md](SECURITY.md) describes, not in an issue.

## Before you start

- Read the [hard rules](AGENTS.md#hard-rules). They apply to every change, whether you write it or a coding agent does (agents read AGENTS.md; Claude Code reads it through CLAUDE.md), and you answer for what an agent writes.
- Read [docs/architecture.md](docs/architecture.md): what runs, how configuration flows, where each rule is enforced, and [which files a common change touches](docs/architecture.md#where-to-make-common-changes).
- Open an issue before adding anything new, such as a component, a dependency or a file with a new role: the stack stays minimal on purpose (rule 6). To add a model, use the **Model request** form, since every addition to the allowlist needs approval first (rule 1). Small fixes, such as a typo, a broken link or a failing check, can go straight to a pull request.

## Set up

Follow the [local Mac setup](README.md#start-here-local-mac-setup) in the README. To work on `MODE=server`, run it in a container on your Mac as [docs/server.md](docs/server.md#test-server-mode-on-a-mac) describes.

## Making a change

- `./scripts/setup.sh` stays idempotent: a second run changes nothing.
- Changing `MODE` in `.env` must keep switching the model everywhere, with no code changes.
- `.env` holds only per-machine settings and secrets. Version pins go in `scripts/runtime.sh` (Brave's in its lockfile), and values the hard rules fix are constants in `services/config.py`.
- Before changing how Ollama, Open WebUI, Brave's MCP server, Pocket TTS, acp-bridge or the IDEs are configured, check their current documentation and link what you read in the pull request (rule 7). They change fast.
- The scripts install nothing system-wide and write nothing outside the repository beyond the exceptions `setup.sh` already documents (rule 8). For a missing prerequisite, they print how to install it.
- When you change a component, port, file's role, configuration flow or enforcement point, update `docs/architecture.md` in the same change, along with the other docs its table names, such as `docs/privacy.md` for anything about what leaves the machine.
- Keep keys, `.env` values, code you can't share and chat content out of issues, pull requests and pasted logs.

## Check your change

- Run the unit tests, which simulate inference and need no models, once `setup.sh` has created the venv:
  ```bash
  .venv/openwebui/bin/python -m unittest discover -s tests -v
  ```
  CI runs them on every push and pull request, along with syntax checks of the scripts and Python files ([test.yml](.github/workflows/test.yml)).
- Run `./scripts/doctor.sh` on a running stack. It should report no `FAIL`.
- If you changed `setup.sh`, run it twice and confirm the second run changes nothing.

## Pull requests

- Fork the repository (or branch, if you have write access) from `main`, and keep each pull request to one topic.
- Write commit subjects like the existing history: the area, then what changed, as in "Gateway: end the Ollama job when a streaming client hangs up".
- Fill in the pull request template. Its checklist follows the hard rules.

## License

Contributions are accepted under the [Apache License 2.0](LICENSE), as its section 5 sets out. If you add material from another project, list it in [NOTICE](NOTICE) with its license.

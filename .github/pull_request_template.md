<!-- Tick what holds, and say why for anything you can't. Delete lines that don't apply. -->

## What and why

<!-- What changes and the problem it solves, the issue it closes ("Closes #123"), and links to the upstream docs you checked. -->

## Checks

- [ ] Unit tests pass: `.venv/openwebui/bin/python -m unittest discover -s tests -v`
- [ ] `./scripts/doctor.sh` reports no `FAIL` on a running stack (`MODE=local` or `server`: say which)
- [ ] If `scripts/setup.sh` changed: a second run changes nothing
- [ ] If the configuration of Ollama, Open WebUI, Brave's MCP server, Pocket TTS, acp-bridge or an IDE changed: checked against its current documentation (linked above)
- [ ] `docs/architecture.md`, and the docs its [table of common changes](https://github.com/techguy0711/privacy-first-local-AI-harness/blob/main/docs/architecture.md#where-to-make-common-changes) names, match the change

## Hard rules

From [AGENTS.md](https://github.com/techguy0711/privacy-first-local-AI-harness/blob/main/AGENTS.md#hard-rules):

- [ ] Only allowlisted models are pulled, configured or suggested
- [ ] Nothing new reports out: no telemetry, analytics or update checks, and no runtime traffic other than Brave Search
- [ ] No source code can reach a search query
- [ ] In local mode, every service still listens on loopback only
- [ ] No secrets in tracked files; configs reference `.env`
- [ ] Nothing beyond what the change needs: no demo apps, sample projects, placeholder code or extra abstractions
- [ ] Nothing installed system-wide or written outside the repository, beyond the exceptions `setup.sh` already documents

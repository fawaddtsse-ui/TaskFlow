# Karken 1.4 coding guidance

## Repository principles

- Think before coding: state assumptions, surface tradeoffs, and ask when requirements or existing behavior are unclear.
- Prefer the smallest complete implementation. Do not add speculative features, abstractions, configuration, or error handling.
- Make surgical changes. Preserve unrelated code and remove only orphaned code created by your change.
- Use verifiable goals: define the behavior to prove, run the smallest relevant test or check, and expand validation only when needed.
- Preserve existing application behavior and the established Flask, SQLAlchemy, Flask-WTF, JavaScript, Docker, and pytest patterns.
- Run targeted tests, `node --check static/js/app.js`, and `git diff --check` after code changes. Use Docker or migration smoke tests when deployment files change.
- Review the diff before handoff. Do not commit virtual environments, caches, uploads, database files, secrets, or credentials.

## Engineering workflow

- For implementation tasks: inspect the relevant code and tests, reproduce or define the expected behavior, make the smallest change, then test it.
- For bug fixes: establish the root cause and a failing reproduction before the fix.
- For reviews: report high-confidence correctness, security, and regression issues before style concerns.
- For completion: verify the repository is clean and synchronized only when a commit or push was requested.

## Available local references

The following repositories are available under `/workspaces/TaskFlow/external-repositories` and may be consulted when their expertise matches the task:

- `superpowers` for software planning, TDD, debugging, verification, and subagent workflows.
- `gstack` for planning, review, browser, and shipping workflows.
- `pstack` for rigorous engineering playbooks and parallel verification.
- `andrej-karpathy-skills` for simplicity and goal-driven execution principles.
- `mattpocock-skills-zh-CN` for engineering and productivity skills.
- `paperclip` for agent-company orchestration, adapters, skills, and repository-specific contribution rules.
- `nanoGPT`, `karpathy`, `posthog`, `freellmapi`, `mattpocock`, and `andrej-karpathy-skills` are reference repositories for relevant implementation research only.

Do not modify or commit external repositories unless the user explicitly requests work in them.

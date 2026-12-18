# Changelog

Both releases are published from this repository by tag (`v*`) through PyPI's trusted publisher.

## 0.1.4

- **Follows `docket-sdk` 0.2.0.** The dependency was pinned to `<0.2`, so installing this package
  beside `docket-server` 0.9+ forced pip to downgrade both to the pre-`subject` SDK and an older
  server. It now requires `docket-sdk>=0.2.0,<0.3`; the 62 tests pass against 0.2.0.
- `examples/e2e_freeze.py` and `examples/e2e_real_registry.py` follow the 13-check gate
  (`required_scopes` on tools, pinned model version/released_at) and lift a freeze in two steps
  (`:request-unfreeze`, then `:unfreeze?request_id=…`). The lockfile follows 0.2.0 too.

## 0.1.3

- **The runner now reads `skills`.** It used to ignore the field entirely: the gate checked the
  catalogue, and the deployment could still run without the capability. `AgentRunner(skills=
  SkillLibrary(path))` verifies every declared skill exists as `<name>/SKILL.md` with non-empty
  instructions, before the grant check and before the first model call; missing ones raise
  `SkillUnavailable` (`skill_unavailable`) with the names. `ctx.skill(name)` serves the text and
  refuses a skill the manifest did not declare. Declared skills are recorded on the run span as
  `agent.skills` and on `RunResult.skills`.

## 0.1.2

- `mcp-lock --registry` reports schema observations (`POST /v1/catalogs/tools/{name}/observations`)
  before it decides, so a scheme that changed after approval reaches the registry's audit trail even
  when the lock write is refused. A failed report is a `[WARN]` on stderr, never a failed build;
  `--no-report` keeps a run offline.
- `python -m docket_runner` runs the same CLI where the console script is not on `PATH`.

## 0.1.1

Metadata only — no code change. The 0.1.0 uploads carried no project links, so an installer
landing on PyPI had no path back to the source, the issues, or the docs. Added `[project.urls]`,
classifiers, keywords, and this file.

## 0.1.0

First public release. Runs an agent under a verified manifest and a live grant: MCP schema lock, journal, telemetry.

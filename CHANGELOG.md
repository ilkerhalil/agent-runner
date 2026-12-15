# Changelog

Both releases are published from this repository by tag (`v*`) through PyPI's trusted publisher.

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

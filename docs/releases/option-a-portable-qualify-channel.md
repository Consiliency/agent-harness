# Option A Portable Qualify Workflow: Fix Grok npm Channel Auto-Discovery

Updated `.github/workflows/seat-portable-qualify.yml` so scheduled auto-discovery queries the
authoritative `@xai-official/grok` `latest` dist-tag and verifies its exact
`optionalDependencies["@xai-official/grok-linux-x64"]` version pin instead of querying
`@xai-official/grok-linux-x64/latest` (which remains stale on npm and caused scheduled runs to fail
meta-package corroboration, aligning with `Consiliency/agent-harness#2437` and Option A Plan §8.1).

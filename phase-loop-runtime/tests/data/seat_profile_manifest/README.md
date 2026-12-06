# Seat profile manifest conformance vectors

The candidate wheel computes this evidence itself and the report confers no authorization.

The runner uses Python, pytest and the repository's existing test dependencies.
Replay the vectors on Linux against this repository's source at the matching
revision, using an already provisioned test environment. Tests build synthetic wheels
with `zipfile`, use deterministic fixture archives and replay the release API with
a local fake `gh`. The runner requires no provider, live host discovery or network.

```sh
SEAT_VECTOR_PYTHON=/path/to/test-environment/bin/python \
  bash phase-loop-runtime/scripts/run-seat-profile-vectors.sh
```

- [Wheel vectors](wheel-vectors.json) specify synthetic wheel mutations, fixed
  digest deltas and expected outcomes. [Wheel goldens](wheel-golden.json) and
  [the fixed profile digest matrix](../seat_profile_digests_jailcore.json)
  supply the starting values. The runner compares audited member hashes with
  the exact ZIP member bytes.
- [Binding vectors](binding-vectors.json) supply separate fictional producer
  identities and expected contract and byte-binding outcomes. The runner constructs
  and pins the fixture archives and distribution hashes from the golden claims
  before running the evaluator. For the mislabeled architecture case, the
  release verifier rejects a manifest with recomputed checksums and the wrong
  digest under the target architecture. The wrong-selection and alternate
  attestation outcomes are consumer contract fixtures. The expiry cases run
  the producer archive check and use inputs representing the output of an
  external attestation verifier. Signature verification belongs to that verifier.
- [Version pins](version-pins.json) bind the receipt tool and schemas to the
  exact bytes for each declared version.

The policy-sensitive outcomes have three independent fields. Portable evidence
matches, the change requires independent policy classification, and the affected
workload requires its applicable exact-key evidence. `evidence_drift` means an
audited member changed while the fixed digests and permissions block stayed
equal. Independent classification is required and the result authorizes
nothing. A comment and a permission change outside the fixed cases can produce
the same observation. `fixed_profile_unchanged` describes the digest matrix.
Independent policy and host checks are still required.

Claude's provider callback carries none of the jailed seat's permission controls.
Separate fixed builder cases measure the Claude TUI wrapper's permission mode,
tools, settings, MCP and agent flags and slash-command control, and the Gemini
wrapper's cwd, slash-command and streaming controls. The callback and builder
digests apply to their fixed cases. Installation, policy classification and
workload qualification belong to the verifier and runtime.

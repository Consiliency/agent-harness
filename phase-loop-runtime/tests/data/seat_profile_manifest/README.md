# Seat profile manifest conformance vectors

The runner uses Python, pytest and the repository's existing test dependencies.
Use an already provisioned environment on Linux. Tests build synthetic wheels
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
  before running the evaluator. The expiry cases use inputs representing
  the output of an external attestation verifier. Signature verification itself
  is outside this fixture.

The policy-sensitive outcomes have three independent fields. Portable evidence
matches, the change requires independent policy classification, and the affected
workload requires its applicable exact-key evidence. The source-comment case
shows raw member evidence drift with the same fixed profile matrix.
`fixed_profile_unchanged` describes the digest matrix alone. The runner checks
the fixtures and producer behavior. Installation, policy classification and
workload qualification belong to the verifier and runtime.

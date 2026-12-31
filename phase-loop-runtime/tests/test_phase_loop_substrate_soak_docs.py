from _contract_docs import contract_doc_text


# TESTDECOUPLE SL-2 (runtime-core): resolve the runtime's OWN contract docs from
# package-data via importlib.resources, not parents[3]/docs, so this test passes
# standalone in the extracted agent-harness layout.
def _regenesis() -> str:
    return contract_doc_text("phase-loop", "substrate-soak-regenesis.md")


def test_regenesis_support_doc_denies_owner_bootstrap_and_direct_writes():
    text = _regenesis().lower()
    for token in (
        "full owner " "dotfiles bootstrap is out of scope",
        "shell profile sourcing is out of scope",
        "ssh setup is out of scope",
        "mcp setup is out of scope",
        "terminal or zellij setup is out of scope",
        "generic 1password setup is out of scope",
        "sibling repository mutation is out of scope",
        "direct regenesis changes are out of scope",
        "direct governed pipeline changes are out of scope",
        "direct portal changes are out of scope",
        "direct greenfield changes are out of scope",
        ".pipeline/** changes are out of scope",
        "raw " "evidence is out of scope",
        "provider " "payloads are out of scope",
        "credentials are out of scope",
        "local environment values are out of scope",
        "legacy .codex/phase-loop/** changes are out of scope",
    ):
        assert token in text
    for forbidden in (
        "must run " "bootstrap.sh",
        "must source " "shell profile",
        "must configure ssh",
        "must configure mcp",
        "must configure zellij",
        "write regenesis",
        "write governed pipeline",
        "write portal",
        "write greenfield",
        "write " ".pipeline",
        "provider " "payload:",
        "credential " "payload",
        "local env " "value",
        "legacy .codex/phase-loop " "write",
    ):
        assert forbidden not in text

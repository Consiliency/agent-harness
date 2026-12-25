from _contract_docs import contract_doc_text


# TESTDECOUPLE SL-2 (runtime-core): resolve from package-data, not parents[3]/docs.
def _doc() -> str:
    return contract_doc_text("phase-loop", "substrate-soak-portal-projection.md")


def test_portal_projection_forbids_direct_dotfiles_outputs():
    text = _doc().lower()
    for token in (
        "portal routing layer",
        "portal display layer",
        "database storage",
        "projection payloads",
        "lifecycle state",
        "portal contracts",
        "auth state",
        "raw " "evidence",
        "provider " "payloads",
        "credentials",
        "local environment values",
        ".pipeline/**",
        "legacy .codex/phase-loop/**",
    ):
        assert token in text
    for forbidden in (
            "write portal",
            "mutate portal",
            "provider " "payload:",
        "credential " "payload",
        "local env " "value",
        "/ho" "me/",
        "/users/",
        "/ro" "ot/",
        "write " ".pipeline",
        "legacy .codex/phase-loop " "write",
    ):
        assert forbidden not in text

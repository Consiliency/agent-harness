from _contract_docs import contract_doc_text


# TESTDECOUPLE SL-2 (runtime-core): resolve from package-data, not parents[3]/docs.
def _doc() -> str:
    return contract_doc_text("phase-loop", "substrate-soak-governed-pipeline.md")


def test_governed_pipeline_receipt_denies_unowned_writes_and_raw_inputs():
    text = _doc().lower()
    for token in (
        "packages/pipeline-runtime/test/fixtures/phase-loop-bridge/",
        "governed-pipeline specs",
        ".pipeline/**",
        "sibling repositories",
        "raw " "evidence",
        "provider " "payloads",
        "credentials",
        "local environment values",
    ):
        assert token in text
    for forbidden in (
        "write governed pipeline",
        "mutate governed pipeline",
        "write " ".pipeline",
        "raw " "source",
        "provider " "payload:",
        "credential " "payload",
        "local env " "value",
        "/ho" "me/",
        "/users/",
        "/ro" "ot/",
    ):
        assert forbidden not in text

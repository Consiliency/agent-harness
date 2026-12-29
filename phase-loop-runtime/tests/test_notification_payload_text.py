"""The payload of a monitor notification: credential shapes are replaced, the rest is kept."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from phase_loop_runtime.observability import NOTIFICATION_PAYLOAD_FIELDS, build_notification_payload

VALUE = "a1B2" * 9  # synthetic


def payload(text, repo="/srv/repo"):
    blocker = {"blocker_class": "missing_secret", "blocker_summary": text, "required_human_inputs": [text]}
    return build_notification_payload(
        repo=Path(repo), roadmap=Path(repo) / "roadmap.md",
        monitor_status={"event_kind": "blocked", "current_status": "blocked", "recommended_action": text,
                        "metrics_summary": {"not_run_count": 3, "not_run_ratio": 0.5}},
        state_summary={"current_phase": "RUNNER", "human_required": True, **blocker,
                       "terminal_summary": {"terminal_blocker": blocker, "next_action": text},
                       "latest_heartbeat": {"log_path": f"{repo}/run.log", "recommended_action": text},
                       "state_path": f"{repo}/state.json"})


@pytest.mark.parametrize("text", [
    "gh" + "p_" + VALUE, "sk-" + "ant-" + VALUE, "AKI" + "A1234567890ABCDEF", f"Authorization: Bearer {VALUE}",
    f"api_key={VALUE}", f"login --token {VALUE}", f"https://user:{VALUE}@example.invalid/x",
    "-----BEGIN RSA PRIV" + f"ATE KEY-----\n{VALUE}\n-----END RSA PRIV" + "ATE KEY-----",
    f"token={VALUE} and then token={VALUE}",
])
def test_a_credential_shape_is_replaced_wherever_the_text_stands(text):
    sent = payload(f"before {text} after")
    assert VALUE not in json.dumps(sent) and text not in json.dumps(sent)
    words = [sent["blocker_summary"], *sent["required_human_inputs"], sent["recommended_action"],
             sent["monitor_status"]["recommended_action"], sent["latest_heartbeat"]["recommended_action"],
             sent["terminal_summary"]["next_action"], sent["terminal_summary"]["terminal_blocker"]["blocker_summary"]]
    assert len(set(words)) == 1 and words[0].startswith("before ") and "<redacted>" in words[0]
    assert words[0].endswith(" after")


@pytest.mark.parametrize("token", [
    "h" + "f_" + "aBcD" * 9, "gh" + "p_" + "aBcD" * 9, "gh" + "s_" + "aBcD" * 9, "gl" + "pat-" + "aBcD" * 5,
    "AK" + "IA" + "ABCD" * 4, "AI" + "za" + "aBcD" * 9, "s" + "k_live_" + "aBcD" * 6,
])
@pytest.mark.parametrize("text", ["the hub refused {} again", "HF_TOKEN={} again", "login --token {} again"])
def test_the_token_of_an_issuer_needs_no_digit(token, text):
    words = payload(text.format(token))["blocker_summary"]
    assert token not in words and "<redacted>" in words and words.endswith(" again")


def test_a_key_that_was_cut_off_is_replaced_to_the_end():
    assert payload("before -----BEGIN PRIV" + "ATE KEY-----\nabc")["blocker_summary"] == "before <redacted>"


@pytest.mark.parametrize("text", [
    f"password='one gh{'p_'}{VALUE} two three'",  # one shape inside another
    f"password={VALUE}-----BEGIN PRIV" + "ATE KEY-----\nabc",  # one shape runs into the next
])
def test_shapes_that_overlap_are_replaced_once(text):
    assert payload(text)["blocker_summary"].strip("'") in {"password=<redacted>", "password='<redacted>"}


@pytest.mark.parametrize("text", [
    "missing secret: NPM_TOKEN", "the server wants basic authentication", "document the --token configuration",
    "Set the secret: PROVIDER_API_KEY_V2", "add the credentials: DEPLOY_TOKEN_2026, then retry",
    "roadmap digest " + "0a1b" * 16 + " does not match", "Expected Digest " + "0a1b" * 16 + ".",
    "the token " + "gh" + "p_ is a prefix", "a token: hf_of_the_first_repository", "the secret: hf_HubToken is missing",
    "password: hunter2", "reorder the task-list", "commit " + "0f" * 20, "run `phase-loop reopen v1 RUNNER --repo /home/x/r`",
])
def test_ordinary_text_is_kept(text):
    sent = payload(text)
    assert sent["blocker_summary"] == text and sent["terminal_summary"]["next_action"] == text


@pytest.mark.parametrize("value", ["PROVIDER2026KEY", "provider_api_key_v2", "Provider_Api_Key_V2", "_API_KEY_V2_"])
def test_only_the_form_of_a_variable_name_is_kept(value):
    assert payload(f"secret: {value}")["blocker_summary"] == "secret: <redacted>"


def test_only_a_digest_after_the_word_is_kept():
    assert payload(f"token {'0a1b' * 16} x")["blocker_summary"] == "<redacted> x"
    assert payload(f"digest {'0A1z' * 16} x")["blocker_summary"] == "<redacted> x"


def test_paths_numbers_and_fields_are_kept():
    repo = "/srv/sk-learn-examples-2026"
    sent = payload("x", repo)
    assert tuple(sent) == NOTIFICATION_PAYLOAD_FIELDS
    assert (sent["repo"], sent["roadmap"], sent["state_path"]) == (repo, f"{repo}/roadmap.md", f"{repo}/state.json")
    assert sent["latest_heartbeat"]["log_path"] == sent["run_log_path"] == f"{repo}/run.log"
    assert (sent["not_run_count"], sent["not_run_ratio"], sent["human_required"]) == (3, 0.5, True)

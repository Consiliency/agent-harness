import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from phase_loop_runtime.claude_agent_view import (
    ClaudeAgentViewAdapter,
    _first_turn_carries,
    _launch_session_id,
    workspace_folder_trust,
    workspace_trust_state,
)


class ClaudeAgentViewAdapterTest(unittest.TestCase):
    def test_lists_sessions_as_non_secret_metadata(self):
        payload = [
            {
                "id": "agent-1",
                "session_id": "session-1",
                "cwd": "/repo",
                "kind": "background",
                "state": "running",
                "status": "active",
                "name": "BG",
                "started_at": "2026-06-19T12:00:00Z",
                "pid": 123,
                "token": "secret",
                "logs": "raw transcript",
                "provider_payload": {"api_key": "secret"},
            },
            {"id": "agent-2", "status": "completed"},
        ]
        adapter = ClaudeAgentViewAdapter(runner=_runner(stdout=json.dumps(payload)))

        result = adapter.list_sessions(cwd="/repo")

        self.assertTrue(result.ok)
        self.assertEqual(tuple(result.command), ("claude", "agents", "--json", "--all"))
        self.assertEqual(result.sessions[0].state, "running")
        self.assertEqual(result.sessions[1].state, "done")
        rendered = json.dumps(result.to_json(), sort_keys=True)
        self.assertNotIn("secret", rendered)
        self.assertNotIn("raw transcript", rendered)
        self.assertNotIn("provider_payload", rendered)

    def test_command_builders_preserve_launch_options_without_invoking_claude(self):
        adapter = ClaudeAgentViewAdapter()

        self.assertEqual(adapter.list_command(), ["claude", "agents", "--json", "--all"])
        self.assertEqual(adapter.logs_command("agent-1"), ["claude", "logs", "agent-1"])
        self.assertEqual(adapter.attach_command("agent-1"), ["claude", "attach", "agent-1"])
        self.assertEqual(adapter.stop_command("agent-1"), ["claude", "stop", "agent-1"])
        self.assertEqual(adapter.remove_command("agent-1"), ["claude", "rm", "agent-1"])
        self.assertEqual(
            adapter.launch_command(
                "do work",
                cwd="/repo",
                name="c2-bg-test",
                model="sonnet",
                effort="high",
                permission="plan",
                plugin_dirs=["/plugins/a"],
                settings="/settings.json",
                mcp_config="/mcp.json",
                add_dirs=["/repo/docs", "/repo/vendor"],
            ),
            [
                "claude",
                "--bg",
                "--name",
                "c2-bg-test",
                "--model",
                "sonnet",
                "--effort",
                "high",
                "--permission-mode",
                "plan",
                "--plugin-dir",
                "/plugins/a",
                "--settings",
                "/settings.json",
                "--mcp-config",
                "/mcp.json",
                "--add-dir",
                "/repo/docs",
                "--add-dir",
                "/repo/vendor",
                "--",
                "do work",
            ],
        )

    def test_malformed_list_output_blocks_without_crashing(self):
        adapter = ClaudeAgentViewAdapter(runner=_runner(stdout="not json"))

        result = adapter.list_sessions()

        self.assertFalse(result.ok)
        self.assertEqual(result.sessions, ())
        self.assertEqual(result.blocker.reason, "agents_list_non_json")

    def test_unknown_state_reduces_to_unknown_metadata(self):
        adapter = ClaudeAgentViewAdapter(runner=_runner(stdout=json.dumps([{"id": "agent-1", "state": "new-state"}])))

        result = adapter.list_sessions()

        self.assertTrue(result.ok)
        self.assertEqual(result.sessions[0].state, "unknown")

    def test_strict_json_rejects_duplicate_keys_non_finite_and_deep_nesting(self):
        for bad_stdout in (
            '[{"id": "a", "id": "b"}]',
            '[{"id": "a", "pid": NaN}]',
            '[{"id": "a", "pid": 1e500}]',
            "[" * 2000 + "]" * 2000,
        ):
            with self.subTest(bad_stdout=bad_stdout[:32]):
                adapter = ClaudeAgentViewAdapter(runner=_runner(stdout=bad_stdout))
                result = adapter.list_sessions()
                self.assertFalse(result.ok)
                self.assertEqual(result.blocker.reason, "agents_list_non_json")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cwd = root / "repo"
            cwd.mkdir()
            config_path = root / ".claude.json"
            for bad_config in (
                '{"projects": {"' + str(cwd) + '": {"hasTrustDialogAccepted": false, "hasTrustDialogAccepted": true}}}',
                '{"projects": {"' + str(cwd) + '": {"hasTrustDialogAccepted": true, "score": NaN}}}',
                "{" * 2000 + "}" * 2000,
            ):
                config_path.write_text(bad_config, encoding="utf-8")
                self.assertEqual(workspace_folder_trust(cwd, config_path=config_path), "unknown")

            config_path.write_text(
                json.dumps({"projects": {str(cwd): {"hasTrustDialogAccepted": True}}}),
                encoding="utf-8",
            )
            mcp_path = cwd / ".mcp.json"
            for bad_mcp in (
                '{"mcpServers": {}, "mcpServers": {}}',
                '{"timeout": Infinity}',
                "{" * 2000 + "}" * 2000,
            ):
                mcp_path.write_text(bad_mcp, encoding="utf-8")
                state = workspace_trust_state(cwd, config_path=config_path)
                self.assertEqual(state["status"], "blocked")
                self.assertEqual(state["mcp"], "invalid_json")

            mcp_path.unlink()
            mcp_path.mkdir()
            state = workspace_trust_state(cwd, config_path=config_path)
            self.assertEqual(state["status"], "blocked")
            self.assertEqual(state["mcp"], "invalid_json")

            transcript = root / "session.jsonl"
            transcript.write_text(
                "\n".join(
                    [
                        "{" * 2000 + "}" * 2000,
                        '{"type": "user", "type": "user", "message": {"content": "nonce-123"}}',
                        json.dumps({"type": "user", "message": {"content": "nonce-ok"}}),
                    ]
                ),
                encoding="utf-8",
            )
            self.assertIsNone(_first_turn_carries(transcript, "nonce-123"))
            self.assertIs(_first_turn_carries(transcript, "nonce-ok"), True)

        self.assertIsNone(_launch_session_id("{" * 2000 + "}" * 2000))
        self.assertIsNone(_launch_session_id('{"id": "a", "id": "b"}'))
        self.assertIsNone(_launch_session_id('{"id": "a", "n": NaN}'))


def _runner(*, stdout, returncode=0):
    def run(command, **kwargs):
        return subprocess.CompletedProcess(command, returncode, stdout=stdout)

    return run


if __name__ == "__main__":
    unittest.main()

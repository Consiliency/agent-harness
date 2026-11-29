"""OD-4 retires agent-harness#1470's inner-sandbox writable-tree grant."""
from pathlib import Path

import pytest

from phase_loop_runtime import panel_invoker as pi


@pytest.mark.parametrize("harness", ["codex", "grok", "gemini"])
@pytest.mark.parametrize("sandbox", ["workspace-write", "read-only", "danger-full-access"])
def test_stale_writable_tree_grant_is_refused_before_any_setup(tmp_path, monkeypatch, harness, sandbox):
    tree = tmp_path / "tree"
    tree.mkdir()
    out = tmp_path / "out"
    def unexpected(*args, **kwargs):
        pytest.fail("retired writable-tree grant reached credential or provider setup")
    monkeypatch.setattr(pi, "_seat_provider_source", unexpected)
    command = [harness, "exec", "--cd", str(tree), "--sandbox", sandbox]
    with pytest.raises(TypeError, match="unexpected keyword argument"):
        with pi._seat_command_profile(command, env={}, cwd=tmp_path, outputs=(out,), writable_tree=tree):
            pytest.fail("retired grant admitted")
    assert not out.exists()


def test_retry_cannot_resurrect_a_checked_writable_tree_grant(tmp_path):
    with pytest.raises(TypeError, match="unexpected keyword argument"):
        with pi._seat_command_profile(["codex"], env={}, cwd=tmp_path, writable_tree_checked=True):
            pytest.fail("checked-grant marker bypassed retirement")


def test_brokered_staged_codex_keeps_no_capabilities_or_writable_grants(tmp_path, monkeypatch):
    calls = []
    out = tmp_path / "out"
    out.mkdir()
    review = tmp_path / "review"
    (review / "reviewed-tree").mkdir(parents=True)
    def run(command, **kwargs):
        calls.append((command, kwargs))
        Path(command[command.index("--output-last-message") + 1]).write_text("AGREE")
        return pi._LegRun(0, "AGREE", "")
    monkeypatch.setattr(pi, "_run_leg_with_liveness", run)
    monkeypatch.setattr(pi, "_leg_auth_ok", lambda *a, **k: (True, ""))
    monkeypatch.setattr(pi, "_codex_command_sandbox_cannot_start", lambda *a, **k:
                        pytest.fail("sealed broker route probed an inner sandbox"))
    rc, text, _ = pi._exec_leg("codex", review, out, env={}, artifact="fixture",
                              broker_prompt="fixture", broker_evidence={})
    assert (rc, text) == (0, "AGREE")
    assert calls
    for command, kwargs in calls:
        assert command[command.index("--sandbox") + 1] == "read-only"
        assert command[command.index("--cd") + 1] == str(out)
        assert not kwargs.get("retain_caps")
        assert "writable_tree" not in kwargs and "writable_tree_checked" not in kwargs


def _read_only_input_cannot_be_written(tmp_path, flag):
    import subprocess
    directory = tmp_path / "input"
    directory.mkdir()
    source = directory / "SOURCE"
    source.write_text("original")
    source.chmod(0o666)
    out = tmp_path / "out"
    out.mkdir()
    # Replace only the provider with a shell; the real profile parses Codex's input flag.
    command = ["/bin/sh", "-c", 'if printf changed > "$1/SOURCE"; then exit 7; fi; cat "$1/SOURCE"',
               "codex-fixture", str(directory), flag, str(directory), "--sandbox", "read-only"]
    with pi._seat_command_profile(command, env={"PATH": "/usr/bin:/bin"}, cwd=out,
                                  role=pi.SeatLaunchRole.PROVIDER_ADMIN) as (owned, profile):
        child = pi.launch_owned(owned, role=pi.SeatLaunchRole.PROVIDER_ADMIN, profile=profile,
                                cwd=str(out), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=True)
        try:
            stdout, stderr = child.communicate(timeout=20)
        finally:
            pi._terminate_process_group(child)
    assert child.returncode == 0, (stdout, stderr)
    assert stdout == b"original" and source.read_text() == "original"
    assert b"Read-only file system" in stderr


@pytest.mark.usefixtures("owned_review_network", "live_seat_attempt")
def test_the_unbrokered_read_only_codex_seat_still_cannot_write_its_tree(tmp_path):
    _read_only_input_cannot_be_written(tmp_path, "--cd")


@pytest.mark.usefixtures("owned_review_network", "live_seat_attempt")
def test_add_dir_is_never_writable(tmp_path):
    _read_only_input_cannot_be_written(tmp_path, "--add-dir")


def test_the_view_refuses_a_writable_tree_that_is_not_a_directory(tmp_path):
    from phase_loop_runtime import sandbox_egress
    bad = tmp_path / "not-a-directory"
    bad.write_text("fixture")
    with pytest.raises(sandbox_egress.SeatIdentityUnverified, match="seat_bind_source_unavailable"):
        pi._seat_filesystem_view(tmp_path, writable_trees=(bad,))


@pytest.mark.parametrize("check", [False, True])
def test_writable_tree_layer_sits_after_readonly_inputs_and_is_not_private(tmp_path, check):
    """Consiliency/agent-harness#1540: pin that every ``writable_trees`` layer is emitted
    after ``readonly_paths`` and ``readonly_files`` with ``private=False`` (so neither a
    mutation reordering it ahead of read-only inputs nor a mutation marking it private can
    survive), and that replaceable output directories cannot mount over it."""
    from phase_loop_runtime import sandbox_egress

    cwd = tmp_path / "cwd"
    cwd.mkdir()
    ro_dir = tmp_path / "ro-dir"
    ro_dir.mkdir()
    ro_file = tmp_path / "ro-file.txt"
    ro_file.write_text("readonly", encoding="utf-8")
    writable = tmp_path / "writable-tree"
    writable.mkdir()

    layers = pi._seat_view_layers(
        cwd,
        readonly_paths=(ro_dir,),
        readonly_files=(ro_file,),
        writable_trees=(writable,),
        check=check,
    )
    destinations = [dest for dest, _private, _args in layers]
    ro_dir_idx = destinations.index(str(ro_dir))
    ro_file_idx = destinations.index(str(ro_file))
    writable_idx = destinations.index(str(writable))

    assert writable_idx > ro_dir_idx
    assert writable_idx > ro_file_idx
    dest, private, args = layers[writable_idx]
    assert dest == str(writable)
    assert private is False
    assert args == ["--bind", str(writable), str(writable)]

    # Marking the writable layer private would let replaceable outputs mount over it and
    # would hide the host exposure check; pin both behavioral consequences directly.
    assert pi._seat_output_anchor(layers, str(writable)) is None
    assert pi._seat_output_anchor(layers, str(writable / "nested")) is None
    assert pi._seat_host_exposed(layers, writable) is True

    if check:
        view = pi._seat_filesystem_view(
            cwd,
            readonly_paths=(ro_dir,),
            readonly_files=(ro_file,),
            writable_trees=(writable,),
        )
        mounts = [
            (view[i], view[i + 2])
            for i in range(len(view) - 2)
            if view[i] in {"--ro-bind", "--bind"}
        ]
        assert mounts.index(("--bind", str(writable))) > mounts.index(("--ro-bind", str(ro_dir)))
        assert mounts.index(("--bind", str(writable))) > mounts.index(("--ro-bind", str(ro_file)))

        holder = tmp_path / "holder"
        holder.mkdir(mode=0o700)
        private_src = holder / "0"
        private_src.mkdir(mode=0o700)
        for blocked_dest in (str(writable), str(writable / "nested")):
            with pytest.raises(
                sandbox_egress.SeatIdentityUnverified, match="seat_bind_source_unavailable"
            ):
                pi._seat_filesystem_view(
                    cwd,
                    readonly_paths=(ro_dir,),
                    writable_trees=(writable,),
                    output_dirs=((str(private_src), blocked_dest),),
                )

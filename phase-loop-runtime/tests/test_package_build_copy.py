import shutil

from _package_build_copy import outside_the_package


def test_the_copy_for_the_build_leaves_out_top_level_products_only(tmp_path):
    root = tmp_path / "source"
    kept = {"pyproject.toml", "src/pkg/build/a.py", "src/pkg/dist/a.py", "src/pkg/tests/a.py"}
    for name in kept | {
        ".venv/a", ".local-check-venv/a", "build/a", "dist/a", "tests/a.py",
        "__pycache__/a", "src/pkg/__pycache__/a", "src/pkg.egg-info/a",
    }:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("", encoding="utf-8")
    copy = tmp_path / "copy"
    shutil.copytree(root, copy, ignore=outside_the_package(root))
    assert {str(p.relative_to(copy)) for p in copy.rglob("*") if p.is_file()} == kept

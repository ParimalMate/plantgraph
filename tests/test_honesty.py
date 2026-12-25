"""The pipeline must not be able to cheat: no access to the generator or the truth."""

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
PIPELINE_FILES = sorted([*(ROOT / "plantgraph").rglob("*.py"), *(ROOT / "sources").rglob("*.py")])
SQL_FILES = sorted((ROOT / "sql").rglob("*.sql"))
TRUTH_WORDS = re.compile(
    r"ground.?truth|tag_pairs|true_asset|lookalikes|incidents\.csv|unit_mixup", re.IGNORECASE
)


def imported_modules(source: str) -> set[str]:
    modules = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module.split(".")[0])
        elif isinstance(node, ast.Call) and getattr(node.func, "id", "") == "__import__":
            modules.add("__import__")
    return modules


def test_there_is_something_to_check():
    names = {path.name for path in PIPELINE_FILES}
    assert {"matching.py", "build.py", "api.py", "historian_api.py"} <= names
    assert len(SQL_FILES) > 15


@pytest.mark.parametrize("path", PIPELINE_FILES, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_pipeline_never_imports_the_generator_or_the_evaluation(path):
    forbidden = {"generator", "evaluation", "importlib", "__import__"}
    assert not imported_modules(path.read_text()) & forbidden


@pytest.mark.parametrize(
    "path",
    [*PIPELINE_FILES, *SQL_FILES, ROOT / "plantgraph" / "config.toml"],
    ids=lambda p: f"{p.parent.name}/{p.name}",
)
def test_pipeline_never_mentions_the_ground_truth(path):
    assert not TRUTH_WORDS.search(path.read_text())


def test_this_check_would_notice_a_cheat():
    assert "generator" in imported_modules("from generator.tags import build_labeled_tags")
    assert "generator" in imported_modules("def f():\n    import generator.assets")
    assert TRUTH_WORDS.search("open('ground_truth/full-42/tag_pairs.csv')")

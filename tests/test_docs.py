"""The docs name only hashes and tests that exist, and the reference matches the code.

The factory accepts only the vault deploy code hash in the scope table, and a
docstring edit moves it, so a stale table would send a depositor to the wrong hash.
"""

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_the_scope_table_matches_the_build():
    page = (ROOT / "docs/reference/factory.md").read_text()
    table = page.split("<!-- audit-scope:start -->\n")[1].split(
        "<!-- audit-scope:end -->"
    )[0]
    out = subprocess.check_output(
        [sys.executable, "script/audit_scope.py"], cwd=ROOT, text=True
    )

    assert out == table, (
        "run `uv run script/audit_scope.py` and paste its output over the table"
    )


def test_every_test_that_the_attack_tables_name_exists():
    defined = set()
    for path in (ROOT / "tests").glob("*.py"):
        defined |= set(
            re.findall(r"^\s*def (?:test_)?(\w+)\(", path.read_text(), re.MULTILINE)
        )
    named = set()
    for row in (ROOT / "docs/concepts/safety.md").read_text().splitlines():
        if re.match(r"\| A\d+[ ,]", row):
            named |= set(re.findall(r"`([a-z0-9_]+)`", row.rsplit("|", 2)[1]))
    assert named and named <= defined, sorted(named - defined)


def test_the_reference_pages_match_the_contracts():
    """The API parts of each reference page come from the docstrings and the source."""
    sys.path.insert(0, str(ROOT / "script"))
    import reference

    for path, text in reference.pages().items():
        assert path.read_text() == text, (
            f"run `uv run script/reference.py`: {path.name} is stale"
        )

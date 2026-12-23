"""Print the audit scope facts as Markdown tables.

Run from the repository root:

    uv run script/audit_scope.py

The tables hold the compiler, and the line count and bytecode hashes of
each contract in scope. Paste the output into docs/reference/factory.md.
"""

from pathlib import Path

import boa
import vyper
from eth_utils import keccak

ROOT = Path(__file__).resolve().parent.parent
CONTRACTS = ["src/vault.vy", "src/factory.vy", "src/allowlist.vy"]


def main() -> None:
    data = {p: boa.load_partial(str(ROOT / p)).compiler_data for p in CONTRACTS}

    print("| Item | Value |")
    print("|---|---|")
    print(f"| Vyper | `{vyper.__version__}` |")
    print(
        "| Compiler flags | None on the command line. Each file sets its own pragmas |"
    )
    print()
    print(
        "| File | Lines | Pragmas | Deploy code hash (keccak256) | Runtime size (bytes) |"
    )
    print("|---|---|---|---|---|")
    for path in CONTRACTS:
        text = (ROOT / path).read_text().splitlines()
        lines = len(text)
        pragmas = ", ".join(
            l[len("# pragma ") :] for l in text if l.startswith("# pragma ")
        )
        d = data[path]
        code_hash = keccak(d.bytecode).hex()
        runtime = len(d.bytecode_runtime)
        print(f"| `{path}` | {lines} | {pragmas} | `0x{code_hash}` | {runtime:,} |")


if __name__ == "__main__":
    main()

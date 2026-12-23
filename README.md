# cc-vaults

`cc-vaults` is a vault framework written in Vyper for Hyperliquid (HyperEVM and HyperCore). You deposit USDC and get vault shares in return. The manager trades the USDC on Hyperliquid (HyperCore) with an agent key (also called an API key) and cannot withdraw USDC.

> [!WARNING]
> This code is not audited. Do not use or deploy vaults with money you can't afford to lose.

## How it works

Once an hour, the vault settles its share price (from its combined value on HyperCore and HyperEVM) for the waiting deposit batch and every due redemption batch, moving any necessary USDC. Anyone can run or check each `settle()` onchain.

Every deposit and every redemption has three steps, as in [ERC-7540](https://eips.ethereum.org/EIPS/eip-7540): request, settle, claim. Anyone can call `claim` to finalize a deposit or redemption after its settle, so a keeper can claim for everyone.

## Documentation

- [Overview](docs/index.md): how a vault works, with a worked example and a glossary
- [Principles](docs/principles.md): the rules that every vault keeps and who uses it
- Concepts: [Deposits](docs/concepts/deposits.md), [Redemptions](docs/concepts/redemptions.md), [Prices](docs/concepts/pricing.md), [Fees](docs/concepts/fees.md) and [Safety](docs/concepts/safety.md)
- Guides: [Deposit and redeem](docs/guides/deposit.md) and [Run a vault](docs/guides/run.md)
- Reference: [Vault contract](docs/reference/vault.md), [Settings and limits](docs/reference/settings.md), [Factory](docs/reference/factory.md) and [Allowlist](docs/reference/allowlist.md)

## Layout

| Path | Contents |
|---|---|
| `src/` | The contracts: `vault.vy`, `factory.vy` and `allowlist.vy`, the share policy of a KYC vault |
| `tests/` | The tests ([Run the tests](#run-the-tests) describes each file) |
| `docs/` | The documentation site |
| `script/` | `keeper.py`, which settles and claims when each is due, its node client `net.py`, and the scripts that build the figures, the reference pages and the code hashes |

## Run the checks

You need Python 3.11 or later and [`uv`](https://docs.astral.sh/uv/). The lockfile pins Vyper 0.4.3, Titanoboa 0.2.8 and hyper-vyper 0.1.2, so run every command through `uv`.

### Install

```bash
git clone https://github.com/crowdcent/cc-vaults
cd cc-vaults
uv sync --locked
```

`--locked` fails if `uv.lock` does not match `pyproject.toml`, so you get the exact toolchain that built the [code hashes](docs/reference/factory.md#code-hashes).

### Run the tests

The tests run in parallel on the Titanoboa local EVM, with [hyper-vyper](https://pypi.org/project/hyper-vyper/)'s simulator, CoreSim, in place of HyperCore, so you need no network or keys.

```bash
uv run pytest
```

| File | What it tests |
|---|---|
| `tests/test_vault.py` | The user stories and the [attacks](docs/concepts/safety.md#attacks). Most tests for an attack start with its number, such as `test_a7_` |
| `tests/test_keeper.py` | One pass of `script/keeper.py`: it sends a call only when the call would succeed |
| `tests/test_unified.py` | The vault in unified account mode, with positions on DEX 0 and a HIP-3 DEX |
| `tests/test_invariants.py` | Random sequences of every action, with a check after each step |
| `tests/test_pulls.py` | The amount of each pull, on random HyperCore accounts |
| `tests/test_docs.py` | The [code hashes](docs/reference/factory.md#code-hashes) match the build, and each test that [Attacks](docs/concepts/safety.md#attacks) names exists |

`FUZZ_EXAMPLES` sets how many random cases `test_invariants.py` and `test_pulls.py` try. The default is 40. To run more:

```bash
FUZZ_EXAMPLES=500 uv run pytest tests/test_invariants.py tests/test_pulls.py
```

### Check the source

Vyper 0.4.3 has a few known compiler bugs. The hyper-vyper source checker rejects code that could trigger most of them, so run it after you change a contract:

```bash
uv run hyper-vyper-check-source src/vault.vy
uv run hyper-vyper-check-source src/factory.vy
uv run hyper-vyper-check-source src/allowlist.vy
```

To compile a contract with the pinned Vyper, run `uv run vyper src/vault.vy`.

## License

Copyright (c) 2026 CrowdCent. cc-vaults is licensed under the GNU Affero General Public License v3.0 (`AGPL-3.0-only`), see [LICENSE](LICENSE). Report a vulnerability as [SECURITY.md](SECURITY.md) describes.

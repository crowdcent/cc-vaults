# Factory

`src/factory.vy` deploys every vault from the same code and makes the seed deposit in the same transaction, so a vault always has shares and a [gift](../concepts/pricing.md#gifts) can't set an absurd price. With `is_vault`, anyone can check that a vault came from this factory, so it runs the code whose hash the factory holds.

The factory does not store the vault's deploy code. The caller passes the code to `create()`, and the factory checks its hash against `vault_code_hash()`, which is fixed at deploy.

## Code size

A contract can hold at most 24,576 bytes of code (EIP-170). The deployed vault is its runtime code plus 256 bytes of immutables, and `test_vault_fits_the_contract_size_limit` checks that it fits. `create()` accepts up to 30,000 bytes of deploy code. [Code hashes](#code-hashes) gives the runtime size and hash of the approved vault code. To print the runtime and deploy sizes:

```bash
uv run python -c "import boa; c=boa.load_partial('src/vault.vy'); print(len(c.compiler_data.bytecode_runtime), len(c.compiler_data.bytecode))"
```

## Code hashes

`script/audit_scope.py` writes the table below, and `tests/test_docs.py` fails when a line count, size or hash in the table differs from its output. After you change a contract, run it from the repository root and paste the output over the table:

```bash
uv run script/audit_scope.py
```

<!-- audit-scope:start -->
| Item | Value |
|---|---|
| Vyper | `0.4.3` |
| Compiler flags | None on the command line. Each file sets its own pragmas |

| File | Lines | Pragmas | Deploy code hash (keccak256) | Runtime size (bytes) |
|---|---|---|---|---|
| `src/vault.vy` | 1384 | version 0.4.3, evm-version cancun, optimize codesize, nonreentrancy on | `0x187e4646242687bb97f13e897417b0468b8ebc320c4b708144a9edf5e87c7d51` | 21,962 |
| `src/factory.vy` | 103 | version 0.4.3, evm-version cancun | `0xff8927620cf84ce1ec05a3a211ff0499a9d5b91b770abda99cf151d112fa1739` | 1,470 |
| `src/allowlist.vy` | 74 | version 0.4.3, evm-version cancun, optimize codesize, nonreentrancy on | `0xf0b63a68a23796ffdcf0332981d99891435e39b279e2b54356a56d7f8d84dc48` | 1,205 |
<!-- audit-scope:end -->

<!-- api:functions:start -->
## Constructor

```vyper
def __init__(vault_code_hash_: bytes32, protocol_fee_: uint256, protocol_recipient_: address)
```

Fix the vault code and the protocol fee that each vault copies.

The factory does not check the fee, and the vault constructor does.

| Parameter | Meaning |
|---|---|
| `vault_code_hash_` | The `keccak256` of the vault's deploy code, from `vyper -f bytecode src/vault.vy` |
| `protocol_fee_` | The bps of each vault's fee that goes to `protocol_recipient_` |

## Functions

### `create`

```vyper
def create(
    vault_code: Bytes[30_000],
    name: String[64],
    symbol: String[32],
    owner: address,
    guardian: address,
    fee_recipient: address,
    policy: address,
    settings: uint256[vault.N_SETTINGS],
    dexes: DynArray[uint32, vault.MAX_DEXES],
    redeem_wait: uint256,
    timelock: uint256,
    mode: uint8,
    seed: uint256,
) -> address
```

Caller: anyone. Deploy a vault and make its seed deposit in the same transaction.

The factory checks only the code hash. Anyone can create a vault that names any address as its owner or guardian, and the factory's deployer chooses `vault_code_hash`, so `is_vault` proves only that this factory deployed the vault. The vault gets the arguments in order, with `protocol_fee` and `protocol_recipient` after `policy`, and no agent. Reverts: `vault code hash mismatch`, any vault constructor revert, and USDC's own error if the seed transfer fails.

| Parameter | Meaning |
|---|---|
| `vault_code` | The vault's deploy code, about 25 KB. Its `keccak256` must equal `vault_code_hash` |
| `name` | The share token's name |
| `symbol` | The share token's symbol |
| `owner` | Not zero. Changed by `transfer_ownership`, then `accept_ownership` |
| `guardian` | The first guardian. Not zero. The owner adds and removes guardians with `set_guardian` |
| `fee_recipient` | Gets the fee shares. Not zero or the vault, and fixed for good. If its key is lost or stolen, the owner can only cut both fees to 0 |
| `policy` | Zero for an open vault, or a contract with `allowed(account) -> bool`, such as the allowlist. Fixed for good. A call from `allowed` back to the vault reverts, except to `supportsInterface` and the getters of constants and immutables |
| `settings` | `FEE`, `DEPOSIT_LIMIT`, `PULL_LEVERAGE` and `MANAGEMENT_FEE`, inside their hard limits. Changed by `propose(0 to 3, value)` |
| `dexes` | The listed HIP-3 DEXes, as perp DEX indexes, with no duplicate. The owner lists one more with `propose(4, dex)` |
| `redeem_wait` | Seconds from a redemption request to its due hour, 1 day to 30 days. Fixed for good |
| `timelock` | Seconds a change waits, at least `redeem_wait` + 7 days. Fixed for good, with no upper limit, so 14 days typed in milliseconds is a timelock of about 38 years |
| `mode` | The HyperCore account mode: 1 standard or 2 unified. Fixed for good |
| `seed` | USDC, 6 decimals, at least $10. The caller approves it to the factory first, and its shares go to a dead address |

Returns the vault's address.
<!-- api:functions:end -->

## Public values

<!-- api:getters:start -->
| Getter | Returns | Meaning |
|---|---|---|
| `vault_code_hash()` | `bytes32` | The hash of the only vault code that `create` accepts |
| `protocol_fee()` | `uint256` | Bps of each vault's fee that goes to `protocol_recipient` |
| `protocol_recipient()` | `address` | Gets the protocol's cut of each vault's fee |
| `is_vault(address)` | `bool` | True for a vault that this factory deployed |
<!-- api:getters:end -->

## Events

<!-- api:events:start -->
### `VaultCreated`

```vyper
event VaultCreated:
    vault: indexed(address)
    owner: indexed(address)
    seed: uint256
```

Logged by [`create`](#create).
<!-- api:events:end -->

## Deploy steps

Run the [source checks](https://github.com/crowdcent/cc-vaults#check-the-source). Deploy the factory with the hash of the vault's deploy code, the protocol fee and its recipient. For no protocol fee, pass 0 and the zero address. Both are fixed for good, in the factory and in each vault it deploys, so a different protocol fee needs a new factory and applies only to that factory's vaults. [Run a vault](../guides/run.md#launch) has the steps for each vault.

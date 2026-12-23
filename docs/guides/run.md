# Run a vault

This guide is for deployers, keeper runners, owner Safe signers, guardians and managers who launch a factory vault and run it day to day.

## Launch

### Prerequisites

| Item | Detail |
|---|---|
| A deployer key | Any EVM wallet with a Hyperliquid mainnet account |
| On the deployer's HyperEVM balance | HYPE for gas ([Costs](#costs)) and USDC for the seed |
| On the deployer's HyperCore spot balance | 1 USDC for the activation fee and 0.01 HYPE to send |
| The owner | A Safe on HyperEVM, never a HyperCore multisig |
| Two guardians | Two other people or Safes. `create()` adds the first, and the owner adds the second after launch ([Keep two guardians](#keep-two-guardians)) |
| The agent key | A fresh key for the OMS that is not a HyperCore user. The owner installs it after activation ([Connect the OMS](#connect-the-oms)) |
| The factory address | From CrowdCent, or [deploy your own](../reference/factory.md#deploy-steps) |
| The vault's deploy code | Your compile of `src/vault.vy` with the locked toolchain, after the [source checks](https://github.com/crowdcent/cc-vaults#check-the-source) |

The examples use [Titanoboa](https://github.com/vyperlang/titanoboa), hyper-vyper and the [Hyperliquid Python SDK](https://github.com/hyperliquid-dex/hyperliquid-python-sdk). The lockfile leaves out the SDK, so add it when you start Python from the repository root:

```bash
uv run --with hyperliquid-python-sdk==0.24.1 python
```

```python
import os
import time

import boa
from boa.network import NetworkEnv
from eth_account import Account
from eth_utils import keccak
from hyper_vyper.testing import forward_precompiles
from hyper_vyper.testing.live import RetryingRPC
from hyperliquid.exchange import Exchange
from hyperliquid.info import Info

RPC = "https://rpc.hyperliquid.xyz/evm"
API = "https://api.hyperliquid.xyz"
USDC_EVM = "0xb88339CB7199b77E23DB6E890353E22632Ba630f"
FACTORY = "0x..."  # from CrowdCent
OWNER_SAFE = "0x..."  # the owner Safe
GUARDIAN = "0x..."  # the first guardian
SECOND_GUARDIAN = "0x..."  # added after launch
AGENT = "0x..."  # the OMS agent key, installed after activation
FEE_RECIPIENT = "0x..."  # gets the fee shares

signer = Account.from_key(os.environ["DEPLOYER_KEY"])
rpc = RetryingRPC(RPC)
forward_precompiles(rpc)
env = NetworkEnv(rpc, fork_try_prefetch_state=False)  # HyperEVM has no debug_traceCall
boa.set_env(env)
env.add_account(signer, force_eoa=True)
assert boa.env.evm.patch.chain_id == 999, "not mainnet"

hl = Exchange(signer, API)
info = Info(API, skip_ws=True)
factory = boa.load_partial("src/factory.vy").at(FACTORY)
vault_code = boa.load_partial("src/vault.vy").compiler_data.bytecode
assert keccak(vault_code) == factory.vault_code_hash(), "vault code hash mismatch"
```

!!! warning "Test the push on mainnet with small amounts"
    Testnet cannot test the push. On mainnet, test the push and the pull with a few dollars first.

### 1. Choose the terms

[`create`](../reference/factory.md#create) lists each argument, and [Settings and limits](../reference/settings.md) gives each hard limit.

| Term | Choose |
|---|---|
| Deposit limit | What you accept to lose to a stolen key ([Deposit limit](../concepts/safety.md#agent-key)). The seed must be below it, or no one can deposit |
| HIP-3 DEXes | Only DEXes with USDC collateral and a deployer that you trust, as perp DEX indexes from the `perpDexs` info request. Independently verify each DEX's collateral token from `perpDexs` and `spotMeta` before calling `create`, because DEXes listed at deploy skip the timelock and cannot be removed. At most `MAX_DEXES` (8) |
| Redemption wait | Long enough for your OMS to free the cash for any redemption at its normal rebalance. CrowdCent uses 7 days |
| Timelock | At least `redeem_wait` + 7 days ([Timelock](../concepts/safety.md#timelock)) |
| Account mode | [1 standard or 2 unified](../reference/factory.md). CrowdCent uses 2 (the example below uses 1 for standard mode; review the [unified mode limits](../concepts/safety.md#known-limits) before taking outside deposits in unified mode) |
| Share policy | Open, or an [allowlist](../reference/allowlist.md) for a KYC vault. The vault's policy and the allowlist's owner Safe are fixed for good, so a new policy or a new owner means a new vault |

### 2. Turn on big blocks

Small HyperEVM blocks hold 3M gas. Big blocks hold 30M gas and come about once a minute. The create needs a big block.

```python
hl.use_big_blocks(True)
assert rpc.fetch("eth_usingBigBlocks", [signer.address]) is True
```

### 3. Create the vault with the seed

For a KYC vault, deploy the allowlist first, with the Safe that removes wallets as its owner. From that Safe, call `set_adder(KYC_ADDER, True)` for the KYC backend's key, and pass the allowlist's address as `policy` below. The seed does not check the policy.

The seed is at least $10, and its shares go to `0x...dEaD`. It also covers the $2 that pulls leave on spot and on DEX 0. With a $10 seed, the last redemption can still fill until the vault has lost about 70% to 80%, and a larger seed covers a bigger loss. Approve the seed, create the vault in the big block, and turn big blocks off so that later transactions use fast small blocks:

```python
ERC20 = boa.loads_vyi(
    "@external\ndef approve(spender: address, amount: uint256) -> bool: ..."
)
seed = 10 * 10**6  # $10
ERC20.at(USDC_EVM).approve(factory.address, seed)

dexes = [1]  # `xyz`, from the `perpDexs` info request
settings = [  # example values, see Settings and limits
    3_000,  # FEE: 30%
    5_000_000 * 10**6,  # DEPOSIT_LIMIT: $5M
    30_000,  # PULL_LEVERAGE: 3x
    0,  # MANAGEMENT_FEE: none
]
vault_address = factory.create(
    vault_code,
    "Example Vault",
    "EXV",
    OWNER_SAFE,
    GUARDIAN,
    FEE_RECIPIENT,
    "0x0000000000000000000000000000000000000000",  # open vault, or the allowlist
    settings,
    dexes,
    7 * 86_400,  # redeem_wait
    14 * 86_400,  # timelock
    1,  # mode: 1 standard, 2 unified
    seed,
)
assert factory.is_vault(vault_address)
hl.use_big_blocks(False)
```

### 4. Activate the HyperCore account

Until the vault has a HyperCore account, CoreWriter actions fail with no error and settle moves no cash. Send 0.01 HYPE from the deployer's HyperCore account to activate it, wait a few seconds, and check:

```python
hype = next(
    f"{t['name']}:{t['tokenId']}"
    for t in info.spot_meta()["tokens"]
    if t["name"] == "HYPE"
)
hl.send_asset(vault_address, "spot", "spot", hype, 0.01)
time.sleep(5)
assert info.user_role(vault_address) == {"role": "user"}
```

!!! danger "Use HYPE to activate. Do not send HyperCore USDC to the vault"
    The value includes HyperCore spot USDC, so USDC that you send on HyperCore is a gift to the current holders. The vault ignores HYPE, so 0.01 HYPE changes nothing.

### 5. Install the agent, run the first settle and check it

1. From the owner Safe, call `approve_agent(AGENT)`, and keep `AGENT` private until the call lands ([Replace the agent key](#replace-the-agent-key)). This call sets the vault's HyperCore account mode and installs `AGENT` under the fixed name `"vault"` ([`approve_agent`](../reference/vault.md#approve_agent)). A vault with no HyperCore account cannot add an agent, so `create` takes none, and this call installs the first one. Wait a few seconds and check that `query_user_abstraction_state` shows the target mode and `extraAgents` and `userRole` list `AGENT` for the vault before the OMS trades. HyperCore drops `"vault"` 90 days after this call ([Rotate the agent key every 60 days](#rotate-the-agent-key-every-60-days)).
2. One hour after the deploy, call `settle()` ([Settle](../reference/vault.md#settle)):

    ```python
    vault = boa.load_partial("src/vault.vy").at(vault_address)
    vault.settle()
    ```

3. Wait a few seconds, then check each call. `extraAgents` shows the `"vault"` agent and its `validUntil` timestamp.

| Call | Expected result |
|---|---|
| `info.query_user_abstraction_state(vault_address)` | `"disabled"` for mode 1, `"unifiedAccount"` for mode 2 |
| `info.extra_agents(vault_address)` | Includes `{"name": "vault", "address": "<agent, lower case>", "validUntil": ...}` |
| `info.user_role(AGENT)` | `{"role": "agent", "data": {"user": "<vault, lower case>"}}` |
| `vault.last_value()` | The seed |
| `vault.balanceOf("0x000000000000000000000000000000000000dEaD")` | `seed * 10**12` |

Last, from the owner Safe, call `set_guardian(SECOND_GUARDIAN, True)` to add the second guardian immediately ([Keep two guardians](#keep-two-guardians)).

### Costs

The gas figures assume that every storage slot is cold and the controller is new.

| Item | Cost |
|---|---|
| Activation | No gas. The sender pays a 1 USDC fee and sends 0.01 HYPE |
| `factory.create` | About 5.3M gas, so it needs a big block |
| `settle()` | About 420,000 gas with one listed HIP-3 DEX and a deposit batch. Each extra listed DEX adds about 20,000, and each pull about 28,000 |
| The largest `settle()`, with 8 listed DEXes | About 1.1M gas, just over a third of a small block ([Fixed rules](../reference/settings.md#fixed-rules)) |
| `requestDeposit` and `requestRedeem` | About 162,000 and 178,000 gas for a new controller |
| `claim(controller)` | About 72,000 gas |
| `stop(salt)` | About 101,000 gas |

The node refuses a transaction unless the sender's HYPE covers the gas limit times the fee cap, and a fee spike multiplies that cap. Keep at least 0.1 HYPE in the keeper wallet.

## Day to day

### Routine jobs

Anyone can call each routine job. CrowdCent runs [the keeper](#run-the-keeper) to call each one except `execute(id)`, which a person calls.

| Job | Call | When |
|---|---|---|
| Settle | `settle()` | Each hour |
| Claim for a controller | `claim(controller)` | After each settle, for each controller with an unclaimed deposit or redemption |
| Apply a timelocked change | `execute(id)` | After the `eta` of a pending change, and within `redeem_wait` of it, or the change expires |
| Stop deposits while money is hidden | `check_dex(dex)` | When HyperCore shows a position on an unlisted DEX, and deposits are open |

#### Run the keeper

`script/keeper.py` runs each minute, and at the second the settle is due, so nobody has time to choose the settle's moment. It simulates `check_dex`, `settle` and `claim`, and sends only the calls that succeed. It never calls `execute(id)` or `stop`.

1. Make a key for the keeper only, in a gitignored env file:

    ```bash
    uv run python -c "from eth_account import Account; print('KEEPER_KEY=0x' + Account.create().key.hex().removeprefix('0x'))" > .env.keeper
    chmod 600 .env.keeper
    ```

2. Print the keeper's address, and send it HYPE on HyperEVM for gas and nothing else:

    ```bash
    set -a && . ./.env.keeper && set +a
    uv run python -c "import os; from eth_account import Account; print(Account.from_key(os.environ['KEEPER_KEY']).address)"
    ```

    [Costs](#costs) gives the amount. Leave big blocks off for this address, so each settle lands in the next small block.
3. Set `KEEPER_RPC` to several nodes, comma separated and best first, and `KEEPER_LOGS_RPC` to the ones that serve `eth_getLogs` over 1,000 blocks. Public nodes stall, fail and rate limit, sometimes several at once, and the keeper moves to the next node that has a recent block. Set `KEEPER_FROM_BLOCK` to the vault's deploy block, so the keeper claims for every controller. Start the keeper under a process supervisor, with `--testnet` on testnet:

    ```bash
    set -a && . ./.env.keeper && set +a
    uv run script/keeper.py VAULT_ADDRESS
    ```

#### Free the cash for redemptions

The manager frees the cash for each redemption before its due hour ([How cash moves](../concepts/redemptions.md#how-cash-moves)).

1. Read `redeem_total(batch)` for the coming hours. Batch `b` is due at `b` × 3,600. `plan()` shows what settle would pull now.
2. By `PULL_AHEAD` before each due hour, free that cash plus `PULL_MARGIN` in spot or on perp DEX 0, because settle pulls from spot first, then DEX 0. In unified mode free it in spot, because HyperCore refuses each pull from a perp DEX. A sale moves its margin and profit to spot.
3. Keep each perp DEX at or under `PULL_LEVERAGE`, because a pull takes nothing from a DEX over it, and spot and idle DEXes keep back what it lacks ([Pull caps](../concepts/redemptions.md#pull-caps)). Each DEX has its own pull cap, so idle USDC on one can't hide high leverage on another. In unified mode, spot also keeps the USDC that HyperCore could move onto a DEX at any time. Set each position's leverage setting above `PULL_LEVERAGE` (for example 5x on a 3x cap) so `margin_used` stays below the margin that the pull cap keeps, and small mark-price ticks do not make HyperCore refuse a pull. In standard mode, avoid large resting orders on a HIP-3 DEX right before a pull, because a resting order reserves margin that `margin_used` does not report.

How the manager frees the cash is its own choice.

### Connect the OMS

The OMS is the manager's trading software. It trades the vault's HyperCore account with an agent key that cannot withdraw, and it keeps these rules:

- It makes each agent key itself and never reuses one. Nobody sends money to an agent address, because HyperCore refuses an agent that is already a HyperCore user.
- It starts trading with a key only after `query_user_abstraction_state` matches the vault's `mode()` and `extraAgents` and `userRole` list that key as the vault's `"vault"` agent.
- It keeps the mandate's limits for each name and for leverage, because the vault limits no position.
- It trades only on perp DEX 0 and the HIP-3 DEXes in `listed_dexes()`. It makes no spot trades and uses no HyperCore vaults or sub-accounts, because the vault's value does not count them, and anyone can stop deposits while it holds a position on another DEX.
- It stops after a `Stopped` event with reason `guardian`, because the vault no longer holds the key.
- It keeps some HYPE in the vault's spot balance and $1 free on DEX 0, for the gas of a pull from a HIP-3 DEX.
- In standard mode it moves USDC to a listed HIP-3 DEX with an `agentSendAsset` from `sourceDex` `""` to `destinationDex` the DEX name, and swaps the two to bring the USDC back. In unified mode HyperCore moves the USDC itself.
- It frees the cash for each redemption before its due hour ([Free the cash for redemptions](#free-the-cash-for-redemptions)).

### Connect the KYC backend

The KYC backend holds the adder key and calls `add(wallet)` as soon as a person passes KYC, so nobody signs each add. It adds a wallet only when both of these are true:

1. The vendor's webhook says the person passed, and the backend has checked the webhook's signature.
2. The same person has signed a message with that wallet, so a wallet address typed into a form is never enough.

The backend never removes a wallet, because the adder key cannot.

#### Remove a wallet

For sanctions or a revoked KYC, the allowlist's owner Safe calls `remove(wallet)`. Each new deposit or redemption request with the wallet as controller reverts `not allowed`. Requests it already made still settle and pay, and its shares still transfer, so a removal is not a freeze. The adder key cannot add the wallet back. Only the Safe can, with `add(wallet)`.

### Change settings

The owner calls `propose(id, new_value)`. A cut and any change of the deposit limit start in that call. For a higher pull cap or a new DEX, anyone can, after the timelock, call `execute(id)` within `redeem_wait`, or the change expires and the owner proposes it again ([How changes take effect](../reference/settings.md#how-changes-take-effect)). Pay each due redemption before the change starts, because its holder asked to leave before it.

#### Add a HIP-3 DEX

1. Make sure that the DEX has USDC collateral and a deployer that you trust.
2. Find its index in the `perpDexs` info request.
3. From the Safe, call `propose(4, dex)`. Id 4 is `ADD_DEX`. The vault logs `Proposed(4, dex, eta)`.
4. After `eta`, anyone calls `execute(4)`, for `ADD_DEX`.
5. Let the OMS move USDC to the DEX and trade on it only after that call. No call drops a DEX ([Add DEX](../reference/settings.md#add-dex)).

#### Check each call before the Safe signs it

`propose(id, new_value)` takes every setting as one number, and a lower number starts in the same call, so the vault accepts many a wrong id or unit. If the signers mean to cut `DEPOSIT_LIMIT` (id 1) with `propose(1, 0)` and send `propose(0, 0)` or `propose(3, 0)`, a fee is 0 for good, because nobody can raise a fee. If they mean a $5,000,000 limit and send `5_000_000`, the limit is $5 immediately. Take each id and unit from [Settings by id](../reference/settings.md#settings-by-id), and simulate each `propose` and read its `Changed` or `Proposed` event before the Safe signs it.

#### Keep two guardians

A guardian stops a bad key without waiting for the owner Safe's signers, and the vault does not count its guardians. Keep at least two, so that one lost guardian leaves one that can act, and add a guardian with `set_guardian` before you remove one.

#### Hand over ownership

A guardian named at `create` stays a guardian after the owner changes, and that guardian can be the old owner itself. No getter lists the guardians, so the new owner reconstructs the list from every `GuardianSet` event, including the one emitted at deploy.

1. The owner calls `transfer_ownership(new_owner)`, and the new owner calls `accept_ownership()`. Neither waits the timelock ([Guardians and owner](../reference/vault.md#guardians-and-owner)).
2. The new owner lists the guardians from each `GuardianSet` event for this vault.
3. The new owner adds its own guardians with `set_guardian` ([Keep two guardians](#keep-two-guardians)).
4. For each old guardian that is still `true` in `guardian(addr)`, the new owner calls `set_guardian(addr, False)`, or keeps it after it confirms who holds that key.

A KYC vault's allowlist keeps its owner, so the old Safe still removes wallets and names adders. If that must change, deploy a new allowlist and a new vault.

### Monitor the vault

[Events](../reference/vault.md#events) lists every event and its fields.

HyperCore precompiles cannot be read at historical blocks, so read `plan()` at the latest block and reconcile positive USDC transfers separately (ignoring zero-amount self-transfers `Transfer(vault, vault, 0)` emitted by the pull guard). For state checks on `waiting_redemptions()` and `redeem_batch()`, read the vault at the settle's block, because a later read makes a healthy vault look late.

| Sign | Action |
|---|---|
| Live `plan().short` is more than the sum of the `amount` of each item in `plan().pulls` on an activated vault: the free margin cannot pay the redemptions due within `PULL_AHEAD`. Do not alert on `short` above 0 alone, because it is also above 0 while a pull is on its way | [Free more cash](#free-the-cash-for-redemptions) before the due hour |
| `Settled` with a negative `asked`, and the vault's HyperEVM USDC balance does not rise by about `-asked` in the next block: a pull was refused or dropped by HyperCore (for example over a cap or over the 10-`sendAsset` per-block limit) | Check HyperCore balances and free cash on spot if needed; the next settle retries |
| `Settled` with `asked == 0` while redemptions due within `PULL_AHEAD` still lack HyperEVM cash at the settle block (with positive redemption price) and an item of live `plan().pulls` has an `amount` above 0: pulls may have been skipped because the zero USDC self-transfer failed | Check USDC pause and vault blacklist status, and verify whether a new redemption entered the `PULL_AHEAD` window after the settle |
| `waiting_redemptions()` is above 0 and (`redeem_batch()` + 1) × 3,600 is at or before the settle's block time: a redemption is late | Free the cash immediately. The management fee stops until it is paid |
| `Stopped` with reason `guardian` | Pause the OMS and [replace the agent key](#replace-the-agent-key) |
| `Stopped` with reason `low price`: the post-fee price fell below `BPS // SPREAD` (including a value of 0), and the key still trades | Find out why HyperCore shows low or zero value. The owner calls `resume()` once a settle counts the money again |
| `Stopped` with reason `dex`: a position on an unlisted DEX, and the key still trades | Find what the key did. If the key is not yours to trust, a guardian calls `stop(salt)`. If it is, the OMS closes the position and moves the USDC home with `agentSendAsset` |
| `Rekeyed` with the zero address: the old key may still trade | A guardian calls `stop(salt)` again immediately, with a new random salt |
| `Settled` with a positive `asked`: a push | Before the next settle, check that the push landed. In standard mode, the perp DEX 0 account value (`clearinghouseState`) must rise by about `asked`. In unified mode, the spot USDC (`spotClearinghouseState`) must rise by about `asked`. If it does not, the next settle reads a value that is too low by the push |
| `Proposed` that you did not expect | A guardian calls `cancel(id)` |
| `AllowedSet` that adds a wallet with no KYC pass in the backend, or `AdderSet` that you did not expect | [Replace the adder key](#replace-the-adder-key) |
| `RoleChanged` or `GuardianSet` that you did not expect | For `agent`, a guardian calls `stop(salt)`. For a guardian change, `pending owner` or `owner`, check the [owner Safe](../concepts/safety.md#owner-and-guardians). Keep a guardian list ([Hand over ownership](#hand-over-ownership)) |

The monitor also reads `clearinghouseState` for each DEX, `openOrders`, the spot balances and the HyperCore vault equity. The vault has no check for spot orders, spot tokens or HyperCore vault equity, so a person looks at each, and a guardian stops a key that hides money there. If the keeper stops, call [`check_dex`](../reference/vault.md#check_dex) yourself.

#### Rotate the agent key every 60 days

HyperCore records a 90-day `validUntil` timestamp on the named `"vault"` agent when it is first added (re-adding the same address does not extend `validUntil`). Always rotate to a fresh key before that timestamp, or late redemptions wait for a new key.

1. Every 60 days, and at most 80 days after the last key rotation, [rotate the key](#replace-the-agent-key) with steps 3 to 5 there: a fresh key in the OMS, then `approve_agent(new_agent)` from the owner Safe, then the OMS switches to the new key.
2. Treat HyperCore's `extraAgents` entry for `"vault"` (`address` and `validUntil`) as authoritative, and treat `RoleChanged` only as an installation attempt. Alert when `"vault"` is missing, mismatches `vault.agent()`, or has `validUntil` under 30 days away.

### Incidents

#### Stop the vault

A guardian or the owner calls `stop(salt)` with a random 32-byte salt, which stops trading and deposits immediately. To refuse new deposits only, the owner cuts `DEPOSIT_LIMIT` to 0 and raises it again later. Deposits that already wait still settle.

The owner calls `resume()` to restart deposits only when the value is whole, so after a key hid value, wait until the money is home and a settle counts it. Call it just after a settle, because it reverts from 5 minutes before the next settle can run. To restart trading, [replace the agent key](#replace-the-agent-key).

#### Replace the agent key

Use these steps after a lost or stolen key and after a guardian's stop ([`approve_agent`](../reference/vault.md#approve_agent) shows the states).

!!! danger "Keep the new agent's address private until `approve_agent` lands"
    Anyone who learns the address first can name it as an agent of their own account, for free. HyperCore then refuses `approve_agent`, the old key keeps trading, and the vault still logs the new key.

    - Collect the Safe signatures locally and execute directly. Do not queue the call in the Safe web app or through the Safe transaction service, which show queued calls to anyone.
    - Send the new key nothing on HyperEVM. It signs only on HyperCore and needs no gas.
    - Do not post the address in chat or email before the call lands.


1. A guardian calls `stop(salt)` with a random 32-byte salt. If the stop is needed because a guardian is hostile, the owner first removes that guardian with `set_guardian(guardian, False)` in its own transaction, so the guardian cannot stop each new key.
2. A stop that HyperCore refuses still logs its replacement, so check `extraAgents` and `userRole` after each stop. If the `Rekeyed` event of the stop shows the zero address, or `extraAgents` or `userRole` still shows the old key as the vault's `"vault"` agent, a guardian calls `stop(salt)` again with a new random salt. If an attacker keeps claiming each `stop` replacement address, skip further `stop` retries and have the owner install a fresh privately generated key directly in step 4.
3. The manager makes a new agent key inside the OMS, so the key never leaves it, and gives the owner its address.
4. The owner calls `approve_agent(new_agent)`, and the new agent starts immediately. If the key is already a HyperCore user, for example because someone sent it $1 while the Safe collected signatures, the call reverts with `agent is a HyperCore user`, the manager makes another key, and the owner repeats this step. The call also succeeds while HyperCore refuses it, when someone named the address as their own agent first, so step 5 is the only proof.
5. Right after the call lands, the OMS starts trading with the new key, but only when `query_user_abstraction_state` matches the vault's `mode()` and `extraAgents` and `userRole` list the new agent as `"vault"` for the vault. If they do not, the manager makes another key, and the owner repeats step 4.
6. Because resting orders and TWAPs survive agent revocation, the new agent immediately cancels each order in `openOrders` and each running TWAP that the old key left, and closes each position that the old key left on an unlisted DEX and moves its USDC home with `agentSendAsset`. If the old key left equity in a HyperCore vault, the new agent asks to withdraw it after the lock-up. The owner calls `resume()` once the value is whole ([Stop the vault](#stop-the-vault)).

!!! danger "Positions and orders stay open while trading is stopped"
    No agent manages the open positions, and late redemptions wait for the new agent. Install it soon.

To rotate a key that is safe, do steps 3 to 5 only. The old agent trades until `approve_agent` replaces it.

#### Replace the adder key

Use these steps when the KYC backend's adder key leaks. No getter lists the adders, so find them from the `AdderSet` events.

1. From the allowlist's owner Safe, call `set_adder(old_key, False)`, so the thief adds no more wallets.
2. Find each wallet that the old key added with no KYC pass in the backend, from the `AllowedSet` events, and call `remove(wallet)` for each. The event does not name the adder, so look at who sent each transaction. Those wallets cannot add themselves back.
3. Make a new key for the backend, and call `set_adder(new_key, True)` from the Safe.

Deposits that those wallets already requested still settle ([Share policy](../concepts/safety.md#share-policy)).

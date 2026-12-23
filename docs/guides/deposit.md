# Deposit and redeem

This is a **developer's guide.** Use this guide to check a vault, deposit, redeem, and find a pending change. It calls the contracts directly with `cast`.

## Initialization

The examples use [Foundry `cast`](https://getfoundry.sh/cast/overview). Set these variables:

```bash
RPC=https://rpc.hyperliquid.xyz/evm
API=https://api.hyperliquid.xyz
FACTORY=0x...   # the factory address from CrowdCent
VAULT=0x...     # the vault to check
ME=0x...        # your address
ACCOUNT=me      # your key, stored once with: cast wallet import me --interactive
USDC=$(cast call $VAULT "asset()(address)" --rpc-url $RPC)
POLICY=$(cast call $VAULT "policy()(address)" --rpc-url $RPC)
```

You need HYPE on HyperEVM for gas, and USDC on HyperEVM to deposit. USDC has 6 decimals, and shares and prices have 18 ([Units](../reference/vault.md#units)).

Every view below uses this command. Replace the view and its types:

```bash
cast call $VAULT "redeem_wait()(uint256)" --rpc-url $RPC
```

## 1. Check that the factory deployed the vault

Do not deposit unless each check passes. Run the last command in a checkout of the commit that CrowdCent names for the factory. [Code hashes](../reference/factory.md#code-hashes) gives the deploy code hash of the published vault code.

```bash
cast call $FACTORY "is_vault(address)(bool)" $VAULT --rpc-url $RPC    # must be true
cast call $FACTORY "vault_code_hash()(bytes32)" --rpc-url $RPC        # must equal
cast keccak $(uv run vyper src/vault.vy -f bytecode)                 # your own compile
```

`is_vault` proves only that this factory deployed the vault with the factory's approved vault code. Because `create` is open to anyone, a stranger can deploy a lookalike vault from the same factory with their own owner, guardians, fee recipient or share policy. Always start from the vault address that CrowdCent publishes, then run the checks above and check `owner()`, `fee_recipient()`, `policy()` and `agent()` below ([Factory](../reference/factory.md#create)).

## 2. Read the terms

[Settings and limits](../reference/settings.md) gives the hard limit of each setting.

| View | What it tells you |
|---|---|
| `redeem_wait()(uint256)` | The least time in seconds from a redemption request to its due hour, which is the next clock hour after it. Fixed |
| `timelock()(uint256)` | Seconds before a raise of the pull cap or a new DEX starts. Fixed |
| `mode()(uint8)` | The HyperCore account mode: 1 standard or 2 unified. Fixed |
| `policy()(address)` | Zero for an open vault, or the contract that checks who can request a deposit or a redemption. Fixed |
| `asset()(address)` | USDC on HyperEVM |
| `setting(uint8)(uint256)` with id 0 to 3 | `FEE`, `DEPOSIT_LIMIT`, `PULL_LEVERAGE`, `MANAGEMENT_FEE` |
| `agent()(address)` | The key that the vault last installed. Zero before the first install and after a guardian's stop |
| `deposits_stopped()(bool)` | True means deposits are stopped |
| `listed_dexes()(uint32[])` | The HIP-3 DEXes that the key may trade on. It may also trade on perp DEX 0 |
| `owner()(address)` | Must be a Safe, so `cast code` on it returns code |
| `fee_recipient()(address)` | Gets the fee shares |
| `guardian(address)(bool)` | True for a guardian. Every guardian, including the first one at deploy, logs a `GuardianSet` event |

Check these points before you deposit:

- The deposit limit is sensible, because it caps what a thief with the agent key can lose ([Deposit limit](../concepts/safety.md#agent-key)).
- You trust the manager's OMS to keep each name small against its market, because the vault limits no position.
- Each listed DEX has USDC collateral and a deployer that you trust.
- If the policy is an allowlist, pass the manager's KYC with this wallet, then check that you are on it: `cast call $POLICY "allowed(address)(bool)" $ME --rpc-url $RPC`. The factory does not check the policy's code, and a hostile policy can return any fake `owner()`. First check that `cast code $POLICY --rpc-url $RPC` is the output of `uv run vyper -f bytecode_runtime src/allowlist.vy` followed by one 32-byte word, the [allowlist](../reference/allowlist.md)'s owner. Only then trust its `owner()`.

## 3. Check the value

1. Read `last_value()`, `totalSupply()` and `high_water_mark()`. `last_value * 10**30 / totalSupply` is the price after the last settle's deposits and redemptions, and the spread they paid can put it just above the `price` that `Settled` logs.
2. Read the `Settled` events:

    ```bash
    cast logs --address $VAULT \
      "Settled(uint256,uint256,int256,uint256,uint256,uint256,uint256,uint256,uint256,uint256,int256)" \
      --from-block $START --rpc-url $RPC
    ```

    Set `START` to the block that created the vault. The public RPC returns logs from at most 1,000 blocks in one call and a few thousand blocks a day, so use a node that serves longer ranges, or read the events on a HyperEVM explorer.

3. Work out what the next settle will read. Read the vault's USDC balance, `waiting_deposits()` and `unclaimed_redemptions()`, and the HyperCore account:

    ```bash
    curl -s $API/info -H 'Content-Type: application/json' \
      -d "{\"type\":\"spotClearinghouseState\",\"user\":\"$VAULT\"}"
    curl -s $API/info -H 'Content-Type: application/json' \
      -d "{\"type\":\"clearinghouseState\",\"user\":\"$VAULT\"}"
    ```

    Add the parts as [The value](../concepts/pricing.md#calculating-the-vaults-value) shows. HyperCore spot USDC is the `USDC` entry's `total` in `spotClearinghouseState`, and the perp account value is `marginSummary.accountValue` in `clearinghouseState`. For a HIP-3 DEX, add `"dex":"<name>"` to the `clearinghouseState` request.

4. Check that `userVaultEquities` is empty and that no unlisted perp DEX holds money, because [the value cannot see money there](../concepts/safety.md#hidden-value).

## 4. Deposit

1. Make sure that deposits are not stopped and that `last_value` plus `waiting_deposits` plus your deposit fits under the limit.
2. Approve the vault and request the deposit. The arguments of `requestDeposit` are the USDC, the controller (the address that claims) and the owner of the USDC. This example deposits $10,000:

    ```bash
    cast send $USDC "approve(address,uint256)" $VAULT 10000000000 \
      --rpc-url $RPC --account $ACCOUNT
    cast send $VAULT "requestDeposit(uint256,address,address)" 10000000000 $ME $ME \
      --rpc-url $RPC --account $ACCOUNT
    ```

3. Wait for the settle, or call `settle()` yourself once the hour has passed. A request in the last 5 minutes before a settle can run waits for the settle after it ([The cutoff](../concepts/deposits.md#request-cutoff)).
4. If the keeper has not claimed your shares, claim them yourself:

    ```bash
    cast send $VAULT "claim(address)" $ME --rpc-url $RPC --account $ACCOUNT
    ```

    To claim to another address or in parts, call `deposit(assets, receiver, controller)` or `mint(shares, receiver, controller)`.

| View | What it tells you |
|---|---|
| `deposit_request(address)((uint256,uint256))` | Your batch and USDC |
| `maxMint(address)(uint256)` | Shares you can claim |
| `balanceOf(address)(uint256)` | Your shares |

While deposits are stopped, take your waiting USDC back with `cancel_deposit(receiver, controller)`. [Requests](../reference/vault.md#requests) and [Claims](../reference/vault.md#claims) list each revert.

## 5. Redeem

1. Request the redemption. The arguments are the shares, the controller and the owner of the shares. You cannot cancel a redemption request:

    ```bash
    cast send $VAULT "requestRedeem(uint256,address,address)" \
      5000000000000000000000 $ME $ME --rpc-url $RPC --account $ACCOUNT
    ```

2. Wait for the fill. Your batch is due at the first clock hour after `redeem_wait` has passed ([Redemptions](../concepts/redemptions.md)).
3. If the keeper has not claimed your USDC, call `claim(address)` yourself. To claim to another address or in parts, call `redeem(shares, receiver, controller)` or `withdraw(assets, receiver, controller)`.

!!! warning "If USDC blocks your address"
    `claim` reverts, so use `redeem` with another receiver before your next redemption request.

| View | What it tells you |
|---|---|
| `redeem_request(address)((uint256,uint256))` | Your batch and shares. The batch × 3,600 is your due time |
| `pendingRedeemRequest(uint256,address)(uint256)` with request id 0 | Shares that wait for a fill |
| `redeem_batch()(uint256)` | The oldest batch not yet filled |
| `maxWithdraw(address)(uint256)` | USDC you can claim |

A controller has one waiting request per side ([Redemption wait](../concepts/redemptions.md#redemption-wait)). To let another address request and claim for you, call `setOperator(operator, true)`. That address can send your money anywhere, so only approve one you'd trust with all of it. If the manager does not free the cash, your redemption waits ([Late redemptions](../concepts/redemptions.md#late-redemptions)).

## 6. Find pending changes

A `PULL_LEVERAGE` increase and a new DEX wait for the timelock, so a redemption request can be paid out before such a change starts, because `redeem_wait` is less than `timelock()` ([Timelock](../concepts/safety.md#timelock)). A new agent key and a guardian change have no timelock, so the Safe owner is as trusted as the agent key.

Read the pending change of the pull cap (id 2) and of a new DEX (id 4), the only changes that wait. Each gives the new value and `eta`, when the change can start. An `eta` of 0 means no change is pending:

```bash
for id in 2 4; do
  cast call $VAULT "pending(uint8)((uint256,uint256))" $id --rpc-url $RPC
done
```
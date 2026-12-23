# Vault contract

`src/vault.vy` is an [ERC-7540](https://eips.ethereum.org/EIPS/eip-7540) vault for requests, on an [ERC-4626](https://eips.ethereum.org/EIPS/eip-4626) share that is an ERC-20 token with 18 decimals. It also implements [ERC-7575](https://eips.ethereum.org/EIPS/eip-7575) (`share` and `vault`) and ERC-165 `supportsInterface`. The contract declares `implements: IERC20` (the compiler checks the share's ERC-20 functions). Each function behaves like its standard unless stated otherwise. `# pragma nonreentrancy on` guards every external function against reentry, except `supportsInterface` and the getters of constants and immutables.

ERC-7540 says that a vault must not push tokens to a user after a request, and that the user pulls them with a claim. Settle never sends tokens to a controller, but anyone can call [`claim(controller)`](#claim) and send it directly to the controller. As a deliberate extension to ERC-7540, a deposit request also first claims the controller's unclaimed deposit, and a redemption request first claims the controller's unclaimed redemption and the owner's unclaimed deposit, so integrators must allow balances to update before an explicit claim. `maxWithdraw` and `maxRedeem` report the controller's full claimable entitlement without reading Circle-specific USDC pause or blacklist state.

## Units

| Quantity | Decimals | Example |
|---|---|---|
| USDC on HyperEVM, and the perp account value | 6 | `1_000_000` is $1 |
| HyperCore spot USDC, as HyperCore reports it | 8 | The vault divides by 100 (`CORE_PER_EVM_USDC`), so `core_spot` in `Settled` has 6 |
| Shares | 18 | `10**18` is 1 share |
| Price (USDC per share) | 18 | `10**18` is $1.00 per share |
| Settings in bps | | `10_000` is 100%, `30_000` is 3x leverage |

`SCALE` is `10**30`:

```
shares = assets * SCALE // price
assets = shares * price // SCALE
price  = value * SCALE // totalSupply
```

Each conversion rounds as below:

| Conversion | Rounds | Favours |
|---|---|---|
| `price = value * SCALE // totalSupply` | Down | The depositor, because a lower price gives more shares |
| Deposit price, `price * (10_000 + SPREAD) // 10_000` | Down | The depositor |
| Redemption price, `price * (10_000 - SPREAD) // 10_000` | Down | The vault |
| Shares of a deposit batch, and of `deposit` | Down | The vault |
| USDC of `mint` | Up | The vault |
| USDC of a redemption batch, and of `redeem` | Down | The vault |
| Shares of `withdraw` | Up | The vault |
| The fee and the fee shares | Down | The holders |
| High-water mark after spread, `ceil(high_water_mark * after / price)` (`after = value * SCALE // totalSupply` after fills; saturates at `max_value(uint256)` if `high_water_mark * after` would overflow) | Up | The holders |

The two floors of the deposit price lose at most about 2 units of 10^-18 dollars per share. At $1 a share, a $1,000,000 deposit gets at most `assets` × 2 × 10^-6 extra share wei, about $2 × 10^-12. The extra grows as 1 / price², and stays far under a cent at any real price.

Each claim rounds alone, so claims leave dust that nobody can claim:

- Each `redeem` or `withdraw` can leave up to 1 micro-USDC in `unclaimed_redemptions`. The value leaves `unclaimed_redemptions` out, so this USDC counts for nobody.
- In `balanceOf(vault)`, each `mint` can leave up to about `SCALE // deposit price` share wei, about 10^12 wei (10^-6 share) at $1. Each `deposit` can leave less than 1 share wei. These shares stay in the supply and no request owns them.

[Fixed rules](settings.md#fixed-rules) gives each fixed rule, and [Settings by id](settings.md#settings-by-id) gives the ids 0 to 4 and their hard limits.

## Revert reasons

Every named revert reason on this page is stored on chain as a revert string, and the hyper-vyper library adds `Unsupported chain` from the constructor on another chain. Checked arithmetic and a precompile read that HyperCore refuses revert with no text on chain. If USDC reverts a transfer in a request, a claim or a cancel, its own error comes through, such as `Blacklistable: account is blacklisted`.

<!-- api:functions:start -->
## Constructor

```vyper
def __init__(
    name_: String[64],
    symbol_: String[32],
    owner_: address,
    guardian_: address,
    fee_recipient_: address,
    policy_: address,
    protocol_fee_: uint256,
    protocol_recipient_: address,
    settings_: uint256[N_SETTINGS],
    dexes_: DynArray[uint32, MAX_DEXES],
    redeem_wait_: uint256,
    timelock_: uint256,
    mode_: uint8,
    seed: uint256,
)
```

Store the roles, settings and DEXes, and mint the seed shares to a dead address, so the supply is never 0.

The factory deploys the vault and moves `seed` USDC into it in the same transaction, and each argument is as in its `create`. The vault starts with no agent, a `last_value` of `seed` and a high-water mark of $1.00. Reverts: `redeem wait`, `timelock`, `seed`, `mode`, `zero role`, `protocol fee`, `not allowed` if the fee recipient, or the protocol recipient with a fee above 0, is zero or the vault, a hard-limit revert, no text for a DEX that never existed, and `Unsupported chain` on a chain other than HyperEVM.

## Shares

### `transfer`

```vyper
def transfer(receiver: address, amount: uint256) -> bool
```

Move shares. The share policy is not checked.

Reverts: `not allowed` if `receiver` is zero or the vault.

### `transferFrom`

```vyper
def transferFrom(sender: address, receiver: address, amount: uint256) -> bool
```

Move shares with an allowance. An allowance of `max_value(uint256)` never decreases.

Reverts: `not allowed` if `receiver` is zero or the vault.

### `approve`

```vyper
def approve(spender: address, amount: uint256) -> bool
```

As ERC-20.

### `setOperator`

```vyper
def setOperator(operator: address, approved: bool) -> bool
```

Let `operator` request and claim for the caller, as ERC-7540.

### `share`

```vyper
def share() -> address
```

The vault itself, as ERC-7575.

### `vault`

```vyper
def vault(asset_: address) -> address
```

The vault itself for `asset`, and zero for any other token, as ERC-7575.

| Parameter | Meaning |
|---|---|
| `asset_` | The asset address to look up |

Returns the vault address, or zero for another asset.

### `supportsInterface`

```vyper
def supportsInterface(interface_id: bytes4) -> bool
```

True for ERC-165 (`0x01ffc9a7`), ERC-7575 vault (`0x2f0a18c5`) and share (`0xf815c03d`), the ERC-7540 operator (`0xe3bc4e65`), async deposit (`0xce3bbe50`) and async redeem (`0x620ee8e4`).

## Value views

### `totalAssets`

```vyper
def totalAssets() -> uint256
```

The value at the last settle.

### `convertToShares`

```vyper
def convertToShares(assets: uint256) -> uint256
```

Shares for `assets` at the last settle, with no spread. Not a live price. Uses a 1 micro-USDC denominator floor when `last_value` is 0.

### `convertToAssets`

```vyper
def convertToAssets(shares: uint256) -> uint256
```

USDC for `shares` at the last settle, with no spread. Unchanged until the next settle succeeds; lending markets check `last_settle()` for freshness.

### `listed_dexes`

```vyper
def listed_dexes() -> DynArray[uint32, MAX_DEXES]
```

The listed HIP-3 DEXes. The key may also trade on perp DEX 0.

## Requests

A request puts USDC or shares into a batch that a settle prices. Each controller has one request per side, so every request id is 0 and the views ignore `request_id`. Only the controller or its operator requests for the controller, and a request first claims the controller's unclaimed deposit or redemption on its side.

### `requestDeposit`

```vyper
def requestDeposit(assets: uint256, controller: address, owner: address) -> uint256
```

Caller: the controller or its operator. Join the next deposit batch. The USDC waits in the vault, outside the value, until a settle prices the batch.

The batch is `deposit_batch`, or the one after it within `CUTOFF` of the next settle. Reverts: `not operator`, `not allowed` if the share policy refuses `controller`, `deposits stopped`, `zero assets`, `deposit limit` if `last_value` plus `waiting_deposits` plus `assets` is above `DEPOSIT_LIMIT`, and `wait for your batch` if the controller's deposit waits in another batch.

| Parameter | Meaning |
|---|---|
| `assets` | USDC, 6 decimals |
| `controller` | The address that owns the request |
| `owner` | The address that pays. The caller must also be `owner` or its operator |

Returns 0, the request id.

### `requestRedeem`

```vyper
def requestRedeem(shares: uint256, controller: address, owner: address) -> uint256
```

Caller: the controller or its operator. Join the redemption batch of the first clock hour after `redeem_wait`. The shares stay in the vault until a settle fills the batch, and nobody can cancel.

The call also claims the owner's unclaimed deposit. Reverts: `not operator`, `not allowed` if the share policy refuses `controller`, `zero shares`, `wait for your batch`, no text if `owner` lacks the shares or allowance, and USDC's own error if it blocks a controller with an unclaimed redemption.

| Parameter | Meaning |
|---|---|
| `controller` | The address that owns the request |
| `owner` | The holder. The caller is `owner` or its operator, or spends a share allowance from `owner` |

Returns 0, the request id.

### `cancel_deposit`

```vyper
def cancel_deposit(receiver: address, controller: address)
```

Caller: the controller or its operator. Send the controller's waiting deposit back to `receiver` while deposits are stopped.

Reverts: `not operator`, `deposits open`, `nothing waiting`.

### `pendingDepositRequest`

```vyper
def pendingDepositRequest(request_id: uint256, controller: address) -> uint256
```

The USDC of the controller's waiting deposit.

### `claimableDepositRequest`

```vyper
def claimableDepositRequest(request_id: uint256, controller: address) -> uint256
```

The USDC of the controller's unclaimed deposit.

### `pendingRedeemRequest`

```vyper
def pendingRedeemRequest(request_id: uint256, controller: address) -> uint256
```

The shares of the controller's waiting redemption.

### `claimableRedeemRequest`

```vyper
def claimableRedeemRequest(request_id: uint256, controller: address) -> uint256
```

The shares of the controller's unclaimed redemption.

## Claims

A request is unclaimed once settle moves past its batch. A claim never checks the share policy. Every claim but `claim` reverts with `not operator`, then with `nothing to claim` when the controller has nothing unclaimed. A claim of part leaves the rest unclaimed, a claim of 0 on an unclaimed request moves nothing, and a claim above the unclaimed amount reverts with no text. `deposit` and `mint` also revert with `not allowed` if the receiver is zero or the vault. The vault has no `preview*` functions, as ERC-7540 requires for async requests.

### `claim`

```vyper
def claim(controller: address)
```

Caller: anyone. Pay the controller's unclaimed deposit and unclaimed redemption into the controller itself, so a keeper can claim for everyone.

Reverts: `nothing to claim` if neither side has anything unclaimed.

### `deposit`

```vyper
def deposit(assets: uint256, receiver: address, controller: address = msg.sender) -> uint256
```

Caller: the controller or its operator. Claim the shares of a deposit, by USDC.

| Parameter | Meaning |
|---|---|
| `assets` | The USDC of the unclaimed deposit to spend |
| `controller` | The caller, if omitted |

Returns the shares, rounded down.

### `mint`

```vyper
def mint(shares: uint256, receiver: address, controller: address = msg.sender) -> uint256
```

Caller: the controller or its operator. Claim the shares of a deposit, by shares.

| Parameter | Meaning |
|---|---|
| `controller` | The caller, if omitted |

Returns the USDC spent, rounded up.

### `redeem`

```vyper
def redeem(shares: uint256, receiver: address, controller: address) -> uint256
```

Caller: the controller or its operator. Claim the USDC of a redemption, by shares. Works while deposits or trading are stopped, unless USDC pauses or blocks the transfer.

Returns the USDC, rounded down.

### `withdraw`

```vyper
def withdraw(assets: uint256, receiver: address, controller: address) -> uint256
```

Caller: the controller or its operator. Claim the USDC of a redemption, by USDC. Works while deposits or trading are stopped, unless USDC pauses or blocks the transfer.

Returns the shares spent, rounded up.

### `maxDeposit`

```vyper
def maxDeposit(controller: address) -> uint256
```

The USDC of the controller's unclaimed deposit.

### `maxMint`

```vyper
def maxMint(controller: address) -> uint256
```

The shares of the controller's unclaimed deposit, at the batch price.

### `maxRedeem`

```vyper
def maxRedeem(controller: address) -> uint256
```

The shares of the controller's unclaimed redemption.

### `maxWithdraw`

```vyper
def maxWithdraw(controller: address) -> uint256
```

The USDC of the controller's unclaimed redemption, at the batch price.

## Settle

### `settle`

```vyper
def settle()
```

Caller: anyone, once an hour. Value the vault, take the fees, price the deposit batch, fill each due redemption batch whose cash is on HyperEVM, and move cash.

1. Value. The HyperEVM cash, HyperCore spot USDC, and the account value on perp DEX 0 and each listed HIP-3 DEX, stopped at 0. In standard mode a HIP-3 value below 0 reads as 0, and without a HyperCore account the HyperCore parts read 0.
2. Fees. The management fee for the seconds since the last settle (capped at `YEAR` per settle), on the lower of the value then and now, then the performance fee above the high-water mark. Each mints shares worth the fee, and the protocol's cut comes out of them. The management fee stops an hour after a redemption falls due unpaid.
3. Deposits. A post-fee price below `BPS // SPREAD` stops deposits with reason `low price`. Otherwise price the deposit batch at the price plus `SPREAD`, unless deposits are stopped.
4. Redemptions. Fill each due batch, oldest first and at most `WALK`, at the price less `SPREAD`, while its USDC is on HyperEVM. When the post-fill price `after` exceeds `price`, the high-water mark scales proportionally (`ceil(hwm * after / price)`), or saturates at `max_value(uint256)` if `hwm * after` would overflow.
5. Cash. Only with a HyperCore account, set the account mode; when the redemption price is above 0, pull what the redemptions due within `PULL_AHEAD` lack (from spot only in unified mode, and skipped when a zero USDC self-transfer fails), or push the surplus to perp DEX 0. A refused pull or push moves nothing.

Reverts: `too early` within `PERIOD` of the last settle, no text when a HyperCore read fails, and USDC's own error when its balance read fails.

### `plan`

```vyper
def plan() -> Plan
```

Pre-settle estimate at the last price less the spread (before the next settle's fees, deposit fills and redemption fills): the cash the redemptions due soon need, the part that is short, and each pull (empty before the vault has a HyperCore account).

Each pull asks `PULL_BUFFER` under its cap.

## Agent key

The OMS trades with an agent key on the vault's HyperCore account. A new vault has no agent, because a vault with no HyperCore account cannot add one, and deposits, settle and redemptions need none. `agent` is zero until the owner installs the first key with `approve_agent`, and after each stop.

### `check_dex`

```vyper
def check_dex(dex: uint32)
```

Caller: anyone. Stop deposits while the vault holds a position on an unlisted perp DEX, where the value cannot see it. The key keeps trading.

The check keeps no record, so it fires again after a `resume` while the position is open. Reverts: `listed DEX`, `no position`, `already stopped`.

## Guardians and owner

The owner can call every guardian function.

### `stop`

```vyper
def stop(salt: bytes32)
```

Caller: a guardian or the owner. Stop trading and deposits immediately.

The stop sets `agent` to zero. With a HyperCore account it installs a replacement agent under the fixed name `"vault"` at `keccak256(abi_encode(vault, salt, blockhash(block.number - 1)))`, an address that nobody holds a key for. A new `"vault"` agent revokes the one before it ([Hyperliquid](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/nonces-and-api-wallets)). If that address is already a HyperCore user, the stop installs nothing and `Rekeyed` logs zero, and a guardian calls `stop` again with a new salt. HyperCore also silently refuses an address that another account claimed as its own agent, even when `Rekeyed` logs nonzero, so confirm revocation off-chain via `extraAgents` or `userRole`. Resting orders and TWAPs from the old key stay open until a new key cancels them. Reverts: `guardian`.

| Parameter | Meaning |
|---|---|
| `salt` | 32 random bytes |

### `resume`

```vyper
def resume()
```

Caller: the owner. Reopen deposits. Trading restarts only with a new key.

A waiting deposit can cancel until this call, so the call has the cutoff of a new request. Reverts: `owner`, `cutoff`.

### `approve_agent`

```vyper
def approve_agent(agent: address)
```

Caller: the owner. Set the account mode and install a new agent under the name `"vault"`, replacing the old one on HyperCore immediately. No timelock.

Queues `set_abstraction` before `add_api_wallet`, so a fresh account enters its target mode before the new key trades. HyperCore drops `"vault"` 90 days after its install and lists it in `extraAgents`, so the owner installs a new key every 60 days. HyperCore silently refuses an address that another account already named as its own agent, so confirm both the account mode and `extraAgents` or `userRole` before trading. Reverts: `owner`, `agent is a HyperCore user` for a zero agent or one that is already a user, because HyperCore would refuse it and leave the old key trading, and `not active` before the vault has a HyperCore account.

### `set_guardian`

```vyper
def set_guardian(account: address, allowed: bool)
```

Caller: the owner. Add or remove a guardian immediately. The owner may also be one.

Reverts: `owner`.

### `propose`

```vyper
def propose(id: uint8, new_value: uint256)
```

Caller: the owner. Change a setting or list a DEX. A change that lowers or keeps a setting, or changes the deposit limit, starts immediately. Nobody can ever raise a fee. Every other change waits for the timelock.

A change that starts immediately also cancels a waiting change of the same id, so an older raise cannot start later. Reverts: `owner`, `unknown setting`, `fee never increases`, a hard-limit revert.

| Parameter | Meaning |
|---|---|
| `id` | 0 fee, 1 deposit limit, 2 pull leverage, 3 management fee, 4 a new DEX |

### `execute`

```vyper
def execute(id: uint8)
```

Caller: anyone. Apply a pending change, from its `eta` until `redeem_wait` after it. Checks the hard limits again.

A late redemption does not hold it back. An expired change stays until the owner proposes again, or a guardian or the owner cancels it. Reverts: `not ready`, `expired`, a hard-limit revert.

### `cancel`

```vyper
def cancel(id: uint8)
```

Caller: a guardian or the owner. Cancel a pending change.

Reverts: `guardian`, `not pending`.

### `transfer_ownership`

```vyper
def transfer_ownership(new_owner: address)
```

Caller: the owner. Name the next owner, who must accept.

Reverts: `owner`.

### `accept_ownership`

```vyper
def accept_ownership()
```

Caller: the named owner. Take over as owner.

Reverts: `pending owner`.
<!-- api:functions:end -->

## Structs

<!-- api:structs:start -->
### `Pull`

```vyper
struct Pull:
    dex: uint32  # constants.SPOT_DEX for spot
    amount: uint256  # HyperEVM USDC
```

### `Plan`

```vyper
struct Plan:  # what settle would do now
    need: uint256  # the cash the redemptions due within PULL_AHEAD need, with PULL_MARGIN
    short: uint256  # the part of `need` that is not on HyperEVM
    pulls: DynArray[Pull, MAX_DEXES + 2]  # spot, DEX 0, then each listed HIP-3 DEX
```

### `Request`

```vyper
struct Request:
    # A deposit's batch is a `deposit_batch` number, and each priced batch adds one.
    # A redemption's batch is a clock hour (timestamp // PERIOD), like `redeem_batch`.
    batch: uint256
    amount: uint256  # USDC for a deposit, shares for a redeem
```

### `Pending`

```vyper
struct Pending:
    new_value: uint256
    eta: uint256
```
<!-- api:structs:end -->

## Public state

<!-- api:getters:start -->
| Getter | Returns | Meaning |
|---|---|---|
| `name()` | `String[64]` |  |
| `symbol()` | `String[32]` |  |
| `decimals()` | `uint8` |  |
| `totalSupply()` | `uint256` |  |
| `balanceOf(address)` | `uint256` | The vault's own holds unclaimed deposit shares and waiting redemption shares |
| `allowance(address, address)` | `uint256` |  |
| `isOperator(address, address)` | `bool` | Controller, then operator |
| `asset()` | `address` | USDC |
| `policy()` | `address` | Zero for an open vault |
| `redeem_wait()` | `uint256` | Seconds from a redemption request to its due hour |
| `timelock()` | `uint256` | Seconds a change waits |
| `mode()` | `uint8` | The HyperCore account mode: 1 standard (`disabled`), 2 unified (`unifiedAccount`) |
| `protocol_fee()` | `uint256` | Bps of each fee that goes to `protocol_recipient` |
| `protocol_recipient()` | `address` | Gets the protocol's cut of each fee |
| `fee_recipient()` | `address` | Gets the rest of the fee shares |
| `owner()` | `address` |  |
| `pending_owner()` | `address` | Named by `transfer_ownership`, until it accepts |
| `guardian(address)` | `bool` |  |
| `agent()` | `address` | Zero from the deploy until the first install, and after each stop |
| `setting(uint8)` | `uint256` | Each setting by id |
| `pending(uint8)` | `Pending` | The pending change of each id, with an `eta` of 0 when none waits |
| `deposits_stopped()` | `bool` | While true, settle prices no deposits and a waiting deposit can cancel |
| `deposit_batch()` | `uint256` | The batch the next settle prices |
| `deposit_total(uint256)` | `uint256` | The USDC of each deposit batch |
| `deposit_price(uint256)` | `uint256` | The price of each priced deposit batch, spread included |
| `deposit_request(address)` | `Request` | Each controller's deposit request |
| `waiting_deposits()` | `uint256` | USDC of every waiting deposit |
| `redeem_batch()` | `uint256` | The oldest redemption hour with waiting shares, or an empty hour when none wait |
| `redeem_total(uint256)` | `uint256` | The shares of each redemption hour |
| `redeem_price(uint256)` | `uint256` | The price of each filled redemption hour, spread included |
| `redeem_request(address)` | `Request` | Each controller's redemption request |
| `waiting_redemptions()` | `uint256` | Shares of every waiting redemption |
| `unclaimed_redemptions()` | `uint256` | HyperEVM USDC of every unclaimed redemption |
| `last_settle()` | `uint256` | The timestamp of the last settle |
| `last_value()` | `uint256` | USDC, after the last settle's deposits and paid redemptions |
| `high_water_mark()` | `uint256` | Per share, after the fees and scaled with each batch's spread |
<!-- api:getters:end -->

## Events

`Transfer`, `Approval`, `DepositRequest`, `RedeemRequest`, `Deposit`, `Withdraw` and `OperatorSet` keep their standard fields and indexes, and `requestId` is always 0. In `Deposit(sender, owner, assets, shares)`, `sender` is the controller and `owner` the receiver. In `Withdraw(sender, receiver, owner, assets, shares)`, `sender` is the caller and `owner` the controller. A redemption request logs a `Transfer` to the vault. `transferFrom(0x0, receiver, 0)` logs a `Transfer` of 0 shares from the zero address, so only a `Transfer` from the zero address with an amount above 0 is a mint.

Nobody can read a HyperCore precompile for a past block, so `Settled` logs the parts of each value. It leaves out the HyperCore block number, because one more read could make settle revert.

<!-- api:events:start -->
### `Transfer`

```vyper
event Transfer:
    sender: indexed(address)
    receiver: indexed(address)
    value: uint256
```

Logged by the [constructor](#constructor), [`transfer`](#transfer), [`transferFrom`](#transferfrom), [`requestDeposit`](#requestdeposit), [`requestRedeem`](#requestredeem), [`claim`](#claim), [`deposit`](#deposit), [`mint`](#mint) and [`settle`](#settle).

### `Approval`

```vyper
event Approval:
    owner: indexed(address)
    spender: indexed(address)
    value: uint256
```

Logged by [`approve`](#approve).

### `DepositRequest`

```vyper
event DepositRequest:
    controller: indexed(address)
    owner: indexed(address)
    requestId: indexed(uint256)
    sender: address
    assets: uint256
```

Logged by [`requestDeposit`](#requestdeposit).

### `RedeemRequest`

```vyper
event RedeemRequest:
    controller: indexed(address)
    owner: indexed(address)
    requestId: indexed(uint256)
    sender: address
    shares: uint256
```

Logged by [`requestRedeem`](#requestredeem).

### `Deposit`

```vyper
event Deposit:
    sender: indexed(address)
    owner: indexed(address)
    assets: uint256
    shares: uint256
```

Logged by [`requestDeposit`](#requestdeposit), [`requestRedeem`](#requestredeem), [`claim`](#claim), [`deposit`](#deposit) and [`mint`](#mint).

### `Withdraw`

```vyper
event Withdraw:
    sender: indexed(address)
    receiver: indexed(address)
    owner: indexed(address)
    assets: uint256
    shares: uint256
```

Logged by [`requestRedeem`](#requestredeem), [`claim`](#claim), [`redeem`](#redeem) and [`withdraw`](#withdraw).

### `OperatorSet`

```vyper
event OperatorSet:
    controller: indexed(address)
    operator: indexed(address)
    approved: bool
```

Logged by [`setOperator`](#setoperator).

### `Settled`

```vyper
event Settled:
    value: uint256  # after deposits and paid redemptions
    core_spot: uint256  # HyperCore spot USDC
    perp_value: int256  # DEX 0 and each listed HIP-3 DEX
    price: uint256  # after the fees, before the spread
    fee_shares: uint256  # the performance fee, the protocol's cut included
    management_shares: uint256  # the management fee, the protocol's cut included
    deposit_batch: uint256
    deposit_assets: uint256  # 0 when the batch waits
    redeem_batch: uint256  # the oldest batch not yet filled
    redeem_shares: uint256  # 0 when no redemption batch was filled
    asked: int256  # USDC pushed, or minus the USDC the pulls asked for
```

Logged by [`settle`](#settle).

### `DepositCancelled`

```vyper
event DepositCancelled:
    controller: indexed(address)
    assets: uint256
```

Logged by [`cancel_deposit`](#cancel_deposit).

### `Proposed`

```vyper
event Proposed:
    id: uint8
    new_value: uint256
    eta: uint256
```

Logged by [`propose`](#propose).

### `Changed`

```vyper
event Changed:
    id: uint8
    new_value: uint256
```

Logged by [`propose`](#propose) and [`execute`](#execute).

### `Cancelled`

```vyper
event Cancelled:
    id: uint8
```

Logged by [`propose`](#propose) and [`cancel`](#cancel).

### `RoleChanged`

```vyper
event RoleChanged:
    role: String[16]  # `agent`, `pending owner` or `owner`
    account: indexed(address)
```

Logged by the [constructor](#constructor), [`approve_agent`](#approve_agent), [`transfer_ownership`](#transfer_ownership) and [`accept_ownership`](#accept_ownership).

### `GuardianSet`

```vyper
event GuardianSet:
    account: indexed(address)
    allowed: bool
```

Logged by the [constructor](#constructor) and [`set_guardian`](#set_guardian).

### `Stopped`

```vyper
event Stopped:  # deposits stop at every stop
    agent_cleared: bool  # `agent` is zero after the stop; confirm revocation on HyperCore via extraAgents or userRole
    reason: String[32]  # `guardian`, `dex` or `low price`
```

Logged by [`settle`](#settle), [`check_dex`](#check_dex) and [`stop`](#stop).

### `Resumed`

```vyper
event Resumed:  # deposits restart
    pass
```

Logged by [`resume`](#resume).

### `Rekeyed`

```vyper
event Rekeyed:
    replacement: address  # zero when the replacement was already a HyperCore user; confirm on HyperCore via extraAgents or userRole
```

Logged by [`stop`](#stop).
<!-- api:events:end -->

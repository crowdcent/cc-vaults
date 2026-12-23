# Allowlist

`src/allowlist.vy` is the share policy of a KYC vault. The vault calls `allowed(account)` on each deposit request and each redemption request, and the request goes through only when its controller is on the list. The KYC backend adds each wallet that passes KYC, and only the owner Safe removes a wallet, so a stolen server key cannot block a holder's next redemption request ([Share policy](../concepts/safety.md#share-policy)).

One allowlist can serve several vaults. It has no upgrade path and no owner transfer, so a new owner means a new allowlist and new vaults.

## Roles

| Role | Can | Cannot |
|---|---|---|
| Owner | Add and remove wallets, and name and remove adders | Change the owner |
| Adder | Add a wallet | Remove a wallet, add back a wallet that the owner removed, or name an adder |

<!-- api:functions:start -->
## Constructor

```vyper
def __init__(owner_: address)
```

Fix the owner for good. A new owner means a new allowlist and new vaults.

Reverts: `zero owner`.

## Functions

### `add`

```vyper
def add(account: address)
```

Caller: an adder or the owner. Allow a wallet that passed KYC.

Only the owner adds back a wallet that the owner removed. Reverts: `adder`, `removed`.

### `remove`

```vyper
def remove(account: address)
```

Caller: the owner. Refuse the wallet's next request. Requests it already made still settle and pay.

Reverts: `owner`.

### `set_adder`

```vyper
def set_adder(account: address, ok: bool)
```

Caller: the owner. Name or remove an adder.

Reverts: `owner`.
<!-- api:functions:end -->

## Public values

<!-- api:getters:start -->
| Getter | Returns | Meaning |
|---|---|---|
| `owner()` | `address` | The Safe that removes wallets and names adders |
| `allowed(address)` | `bool` | On the list. The vault calls it |
| `adder(address)` | `bool` | Can add wallets |
| `removed(address)` | `bool` | Removed by the owner and not added again |
<!-- api:getters:end -->

## Events

<!-- api:events:start -->
### `AllowedSet`

```vyper
event AllowedSet:
    account: indexed(address)
    allowed: bool
```

Logged by [`add`](#add) and [`remove`](#remove).

### `AdderSet`

```vyper
event AdderSet:
    account: indexed(address)
    allowed: bool
```

Logged by [`set_adder`](#set_adder).
<!-- api:events:end -->

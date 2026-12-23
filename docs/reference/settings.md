# Settings and limits

A vault has three tiers of rules: [fixed rules](#fixed-rules) and hard limits in the code, [deploy-time choices](factory.md#create), and [settings](#settings-by-id) that the owner changes with `propose(id, new_value)` inside the hard limits.

## How changes take effect

A change that only restricts the manager, and any change of the deposit limit, [start immediately](../concepts/safety.md#timelock), and so do `resume()`, `approve_agent` and `set_guardian`. Every other change waits the [timelock](../concepts/safety.md#timelock). The vault keeps one pending entry per id, and [Guardians and owner](vault.md#guardians-and-owner) gives what `propose`, `execute` and `cancel` do to it.

### Which changes start immediately

| Id | Name | Starts immediately | Waits the timelock |
|---|---|---|---|
| 0, 3 | `FEE`, `MANAGEMENT_FEE` | The new value is lower or the same | Never. A higher fee reverts |
| 1 | `DEPOSIT_LIMIT` | Always | Never |
| 2 | `PULL_LEVERAGE` | The new value is lower or the same | The new value is higher |
| 4 | `ADD_DEX` | Never | Always |

`MATRIX` in `tests/test_vault.py` checks this table for every id.

## Settings by id

`setting(id)` returns the value of ids 0 to 3, and the constructor takes them as `settings_` in this order. Id 4 takes a perp DEX index. A wrong id can cut a fee to 0 for good, so [check each call](../guides/run.md#check-each-call-before-the-safe-signs-it) before the Safe signs.

| Id | Name | Unit | Hard limit | CrowdCent value |
|---|---|---|---|---|
| 0 | `FEE` | bps of the gain above the high-water mark | 0 to 5,000 (50%) | 3,000 (30%) |
| 1 | `DEPOSIT_LIMIT` | USDC, 6 decimals | None | `5_000_000 * 10**6` ($5M) |
| 2 | `PULL_LEVERAGE` | bps, 10,000 = 1x. The redemption pull cap: the leverage that a pull leaves behind at most | 10,000 to 100,000 (1x to 10x) | 30,000 (3x) |
| 3 | `MANAGEMENT_FEE` | bps of the value per year of 31,536,000 seconds | 0 to 500 (5%) | 0 |
| 4 | `ADD_DEX` | HIP-3 perp DEX index | Not DEX 0, not listed, at most `MAX_DEXES` listed, and the DEX's account read answers | USDC-collateral DEXes only |

Each hard-limit revert but one returns its text on chain ([revert reasons](vault.md#revert-reasons)):

| Setting | Revert |
|---|---|
| Any id above 4 | `unknown setting` |
| `FEE` | `fee above 50%`, `fee never increases` |
| `MANAGEMENT_FEE` | `fee above 5%`, `fee never increases` |
| `PULL_LEVERAGE` | `leverage 1x to 10x` |
| `ADD_DEX` | `listed DEX` for DEX 0 or a listed DEX, `too many DEXes`. For a DEX index that never existed, the account read reverts with no string |

A `DEPOSIT_LIMIT` of 0 stops every new deposit request ([`requestDeposit`](vault.md#requestdeposit)). `PULL_LEVERAGE` sets each [pull cap](vault.md#plan) and limits no trade. Spot also keeps the deficit of a DEX worth less than 0, except a HIP-3 DEX in standard mode, which reads as 0. In unified mode an isolated position's margin counts in the margin that spot keeps, but HyperCore never tops that position up from spot. So after an isolated loss, a redemption can wait for the manager.

### Add DEX

From the moment anyone executes the change, the key may trade on the DEX and the value counts the DEX's account. Before that, a position there lets anyone stop deposits with `check_dex`, and the value leaves out USDC there, so the OMS moves USDC to the DEX only after the change starts.

A DEX cannot be removed, because that would take its USDC out of the value in one block. If the owner removed a DEX with $200,000 from a $1,000,000 vault, a $100,000 deposit at the next settle would get shares worth about $122,000.

A new agent and a guardian change are not settings. The owner calls `approve_agent` and `set_guardian`, and each starts immediately ([Guardians and owner](vault.md#guardians-and-owner)).

## Fixed rules

These constants are the same for every vault. A page or a keeper takes them from this table or from `src/vault.vy`.

| Constant | Value | Use |
|---|---|---|
| `PERIOD` | 3,600 seconds | Time between settles |
| `CUTOFF` | 300 seconds | A deposit this close to a settle joins the next batch |
| `SPREAD` | 5 bps | Added to the deposit price and taken from the redemption price. The holders keep it. Settle stops deposits below a price of 2,000 raw units, because 5 bps of a smaller price rounds to 0 |
| `WALK` | 12 | Redemption hours that one settle fills, and that it adds up for the pull |
| `PULL_MARGIN` | 100 bps (1%) | Extra USDC on a pull, for a price rise before the next settle. It rounds up, so even a redemption of one micro-dollar has a margin. It is also the band in which settle moves no cash |
| `PULL_AHEAD` | 7,200 seconds | Settle pulls for the redemptions due this soon. Later redemptions stay in the vault |
| `PULL_BUFFER` | 50 bps (0.5%) | How far under its pull cap a pull asks |
| `CORE_RESERVE` | 2,000,000 ($2) | USDC that a pull leaves on spot and on perp DEX 0 for the transfer gas and the first send's fee |
| `MAX_DEXES` | 8 | Most listed HIP-3 DEXes. HyperCore runs at most 10 `sendAsset` actions per HyperEVM block globally across all transactions and contracts, so 8 HIP-3 DEXes plus spot and DEX 0 fit inside that 10-action limit and inside a small block ([Costs](../guides/run.md#costs)) |
| `TIMELOCK_MARGIN` | 604,800 seconds (7 days) | The timelock is at least `redeem_wait` plus this |
| `DEAD` | `0x000000000000000000000000000000000000dEaD` | Holds the seed shares |
| `MAX_PROTOCOL_FEE` | 2,000 bps (20%) | The most of each fee that a factory can give `protocol_recipient` |
| `YEAR` | 31,536,000 seconds (365 days) | The year of `MANAGEMENT_FEE`, and the maximum elapsed seconds billed by one settle |

The redemption constants depend on each other:

| Constant | Depends on |
|---|---|
| `WALK` | More hours than `PULL_AHEAD` covers |
| `PULL_AHEAD` | Two `PERIOD`s |
| `PULL_MARGIN` | Over `PULL_BUFFER`, so the margin covers what a pull leaves |
| `CORE_RESERVE` | A seed of at least 5 × `CORE_RESERVE` |
| `redeem_wait` | The time the manager has to free the cash. Shorter makes redemptions late more often, and longer keeps holders waiting |

# Safety

The manager must not be able to withdraw value. This page explains who could try to hurt a depositor, what they can do and what stops or limits them. [Attacks](#attacks) lists every attack.

## Roles

Each role is an address that the vault compares with `msg.sender`, and each role action is one named function, so no function runs a call that its caller chooses. The vault never reads `tx.origin`, which breaks contract wallets.

| Role | Can | Cannot |
|---|---|---|
| **Owner** (a Safe) | Propose changes, install a new agent with `approve_agent`, add or remove a guardian with `set_guardian`, `resume()` deposits, move ownership in two steps. All that a guardian does | Increase a fee, move the fee recipient, skip the timelock for a raise of the pull cap or a new DEX, move the vault's money, set the high-water mark |
| **Guardian** | `stop(salt)` trading and deposits, cancel a pending change | Make a change, install an agent, move money, reopen deposits |
| **Agent** (the agent key) | Place orders for the vault's HyperCore account, and the actions in [Hidden value](#hidden-value) | Withdraw, send or approve anything for the vault. It has no role in the vault contract |
| **Fee recipient** | Get the fee shares at each settle | Anything else |
| **Anyone** | Request for their own controller, `claim(controller)` for any controller, cancel their own waiting deposit while deposits are stopped, call `settle()`, `check_dex` and `execute(id)` | Anything else |

Anyone can launch a vault from the factory, so you trust its deployer with the trading risk and with the [share policy](#share-policy). The share policy, `fee_recipient`, `redeem_wait`, the timelock and the account mode never change after deploy.

The factory has no role after the deploy. Never give a role to a HyperCore multisig, because the multisig's original wallet still controls its HyperEVM address. Use a different key for the agent, for each guardian and for the owner Safe, because the vault does not check this. A key that is both the agent and a guardian lets one theft stop every new agent until the owner removes that guardian. Keep at least two guardians ([Keep two guardians](../guides/run.md#keep-two-guardians)).

## Agent key

The OMS signs every order with an agent key, which can trade but can't withdraw. HyperCore refuses every withdrawal, approval and send to another account that the key signs for the vault. The key can still put USDC in a HyperCore vault or create a sub-account ([Hidden value](#hidden-value)).

A stolen agent key is a compromise of the vault, because it can lose the money in trades or hide it. The vault can't see an order before HyperCore runs it, and it limits no position. So the OMS holds the trading limits, a guardian stops a bad key, and the deposit limit caps what it can lose.

A new vault has no key until the owner installs one. Deposits and settles work without it.

**Trading against the thief.** From their own account, the thief sells 1,000,000 of a thin coin worth $1 at $2. With the agent key, the thief buys the coin for $2M of a $5M vault, and the vault loses $1M. No check fires, because the value counts the position. A guardian stops the key, but the loss comes first, so only the deposit limit caps it.

**Mandate breaches.** An OMS bug puts 60% of a $5M vault, $3M, in one name. Nothing onchain fires, because the value still counts every dollar. The next rebalance sells the position, or a guardian stops the key. The vault has no limit per name, because settle's gas would grow with the portfolio, and a thief would just repeat the trade in the next name.

**Deposit limit.** The deposit limit refuses a deposit that would take the value above it. It counts the value at the last settle and the waiting deposits. That keeps what a stolen key can lose or hide near the limit, though gains can take the value past it and the owner can raise the limit immediately. The code doesn't cap the limit, so [check it before you deposit](../guides/deposit.md#2-read-the-terms).

### Hidden value

A key can move money to a place that [the value](pricing.md#calculating-the-vaults-value) does not count, so the price falls and a deposit buys shares cheap.

| Place | Defence |
|---|---|
| A position on an unlisted perp DEX | Anyone calls [`check_dex(dex)`](../reference/vault.md#check_dex), which stops deposits |
| Plain USDC on an unlisted perp DEX | None, because a gift can put USDC there. The value leaves it out until the key moves it back |
| A resting spot order, whose fill turns USDC into a token that the value does not count | None |
| Equity in a HyperCore vault | None |
| Spot tokens from an IOC buy | None, because a token balance looks the same as a gift |
| A sub-account | None, because no precompile lists sub-accounts |

If a key moves $600,000 of a $1,000,000 vault to an unlisted DEX and opens a position there, a new deposit pays $0.40 for a share worth $1. Anyone can call `check_dex` with that DEX to stop deposits. For the other places, a guardian stops the key, and the deposit limit caps the loss.

The check doesn't stop the key, because only a key can close the position. If it did, anyone could stop each new key while the old key's position was open.

**Redemptions while value is hidden.** A redemption fills at the settle price, and that price leaves the hidden money out. Alice and Bob each hold half of a $1,000,000 vault with a 20% performance fee, and Alice asks to redeem.

| Step | Value | What happens |
|---|---|---|
| The key moves $600,000 to an unlisted DEX and opens a position | $400,000 | Anyone calls `check_dex`, and deposits stop. The key keeps trading |
| Alice's half fills at $0.40 a share | $200,100 | Alice gets $199,900 for shares worth $500,000 |
| The key closes the position, and the $600,000 comes back | $800,100 | The return reads as a gain above the high-water mark, so the manager gets $59,970 of fee shares. The holders who stayed have $740,130 |

Stopping the key would not pay Alice more, because the money is hidden at her settle either way.

### Stops

Only a guardian or the owner stops trading, with [`stop(salt)`](../reference/vault.md#stop), which also stops deposits. A check stops deposits only. Trading restarts only with a new key ([Replace the agent key](../guides/run.md#replace-the-agent-key)).

- **What an old key left.** A thief opens $50,000 of positions on a DEX that the vault does not list, and a guardian stops the key. No check stops the new key, so it closes the position. Resting orders and TWAPs that the old key placed can still fill until the new key cancels them.
- **A claimed agent address.** Anyone can name any address as an agent of their own account, for free. If they do that to a new agent's address before `approve_agent` or `stop` lands, HyperCore refuses the call, the old key keeps trading, and the vault does not notice. So the owner keeps a new agent's address private until the call lands, which a careless signer can break, and a guardian checks HyperCore after each stop.
- **A key expires.** HyperCore drops the vault's key after 90 days, so the owner installs a new one [every 60 days](../guides/run.md#rotate-the-agent-key-every-60-days).

## Owner and guardians

A stolen owner Safe is a compromise of the vault, like a stolen agent key, and the vault accepts that. A thief who takes the owner Safe of a $5M vault installs their own key in one call, removes the guardians immediately, and loses the money in trades against their own account, as in the [trade against the thief](#agent-key). The thief still cannot move the fee recipient, raise a fee, or skip the timelock for a raise of the pull cap or a new DEX. The thief can raise the deposit limit immediately, so the limit caps nothing here. Keep the Safe's signers on separate devices.

A hostile guardian can stop the vault and cancel pending changes. The owner removes them immediately with `set_guardian` and installs a new key. Settles and claims go on during a stop.

A guardian working with a depositor can time one stop. If the next price would be too high, the guardian stops just before the settle and the depositor cancels. If it would be too low, the depositor lets the deposit buy. With a $1,000,000 deposit in a $4,000,000 vault and mark prices 0.5% behind a rise, that takes about $3,600 from the holders. A stop also drops the key, so it is obvious and works once. Anyone can time `check_dex` the same way if the vault holds a position on an unlisted DEX, but the keeper calls it before each settle.

### Timelock

A cut and any change of the deposit limit start immediately, because they move no money to a thief. A raise of the pull cap and a new DEX wait the timelock, and `propose` refuses a fee raise.

The timelock is at least `redeem_wait` + 7 days, so a holder who disagrees can redeem first, and a guardian can cancel a change while it waits. A manager who holds back the cash can still keep that redemption late past the change, so a holder trusts the manager for this, as for the trading risk. A change expires if nobody executes it within `redeem_wait` after its eta, so a 5x proposal can't wait for a year and start in one block. The vault cannot read a new DEX's collateral or judge its deployer, so the guardians judge both and cancel a listing they distrust. In the figure, the owner proposes a 10x pull cap on day 0, and Alice requests a redemption the same day.

--8<-- "docs/assets/figures/timelock.svg"

A cut sells nothing, but it can make redemptions wait. With `PULL_LEVERAGE` cut to 1x, a pull keeps every DEX's whole notional, so a redemption that needs more than the idle cash waits until the manager sells. A raise back waits the whole timelock.

The owner calls `resume()` only when the value is whole, because after a key hid value an early resume lets a deposit buy shares cheap.

## Share policy

The deployer fixes the share policy at deploy: open, an allowlist or a KYC registry. It checks the controller of each deposit request and each redemption request, and shares move like any ERC-20 in between. CrowdCent's KYC vaults use `src/allowlist.vy`: the KYC backend adds each wallet that passes KYC, and only the owner Safe removes one. The allowlist is public, so anyone can see which wallets passed KYC.

An operator acts for its controller. If Alice passes KYC and makes Bob her operator, Bob can put his own USDC in through Alice's request and take it back to himself.

- **Shares sent to someone without KYC.** An approved holder sends shares to Bob, who never passed KYC. The transfer goes through, but Bob's redemption request reverts until he passes KYC.
- **A stolen adder key.** Mallory takes the KYC backend's adder key and adds 20 wallets that never passed KYC. In a $2,000,000 vault with a $2,500,000 limit, they can deposit at most $500,000. The key cannot touch money, remove a wallet or add back one that the owner removed. The owner Safe removes the 20 wallets and the adder ([Replace the adder key](../guides/run.md#replace-the-adder-key)).
- **A policy that refuses redemptions.** The policy can refuse a new redemption request, but it can never stop one already made. If a hostile deployer drops every holder of a $1,000,000 vault with a 5% management fee, they cannot leave and pay about $50,000 a year, because the fee stops only for a late redemption.

## Known limits

1. **HIP-3 collateral.** The vault can't read a DEX's collateral token, so only list USDC DEXes. It would count any other token as dollars, and pulls from that DEX would fail.
2. **HIP-3 pulls.** If a HIP-3 DEX keeps refusing a pull, the redemption waits, even when a later DEX has idle cash.
3. **Unified mode.** HyperCore moves USDC between spot and each DEX on its own. A large price move just before a pull lands can make it fail, and the redemption waits for the next settle. If a liquidation takes the whole account, deposits stop, waiting depositors can cancel and due redemptions wait. Two cases are still open: a DEX worth less than 0, and a jump in a DEX deployer's oracle.
4. **Circle credits late.** If a push hasn't landed by the next settle, the price is too low and new deposits buy cheap. With a $20,000 push missing from a $100,000 vault, a $50,000 deposit batch takes about $7,700 from the holders. The manager checks that each push landed.
5. **Block-wide pull limit.** HyperCore runs at most 10 pulls per HyperEVM block across all contracts and silently drops the rest. Someone who fills them just before `settle()` can delay redemptions by an hour each time, but gains nothing.
6. **Agent actions.** The agent key can send some of the trading fees to a referrer. With $10,000, it could also make the vault's account the leader of a new HyperCore vault.
7. **Hyperliquid validators.** They can remove a market and settle it at a price they choose, or pause the bridge. Settle reads no market, only the account of each listed DEX, and that read still answers when every market on the DEX is delisted. A refused push moves nothing, and settle goes on. If the CoreWriter contract itself reverts, every settle reverts until it stops.
8. **Auto-deleveraging.** Hyperliquid can close a profitable position. The price stays correct, but the vault loses the gain.
9. **Pull gas.** HyperCore charges gas for each pull, from HYPE first and then from USDC on spot or DEX 0. In standard mode, many tiny redemptions over weeks can use up both, and then pulls from HIP-3 DEXes fail and redemptions wait. Anyone can fix it by sending the vault's HyperCore account some HYPE.

## Attacks

| Status | Meaning |
|---|---|
| :material-shield-check:{ .status title="Stopped" } **Stopped** | The attack cannot work |
| :material-shield-half-full:{ .status title="Limited" } **Limited** | The attack can work, but the loss has a known limit |
| :material-shield-alert-outline:{ .status title="Accepted" } **Accepted** | The vault accepts this known loss |

The tests are in `tests/test_vault.py` unless the cell says otherwise, and the names leave out the `test_` prefix.

**Agent key**

| # | Attack | Defence | Status | Test |
|---|---|---|---|---|
| A15 | Withdraw the money. | HyperCore refuses every send out of the account that the agent signs: `withdraw_from_bridge`, `usd_transfer`, `spot_transfer`, `send_asset`, `approve_builder_fee`, `approve_agent`, `usd_class_transfer` and `convert_to_multi_sig_user`, and each order with a builder code ([Agent key](#agent-key)). | :material-shield-check:{ .status } Stopped | none |
| A16 | Trade against your own account in a thin market. | A guardian stops the key, and the deposit limit caps the loss ([Safety](#agent-key)). | :material-shield-half-full:{ .status } Limited | `deposit_limit_counts_waiting_deposits` |
| A17 | Trade past the mandate's limit for a name or for leverage. | The OMS holds the limits, and a guardian stops the key ([Safety](#agent-key)). | :material-shield-alert-outline:{ .status } Accepted | `a24_a_stop_installs_a_fresh_address_on_hypercore` |
| A18 | Hide value where the value cannot see it, and buy shares cheap. | `check_dex` stops deposits while the vault holds a position on an unlisted DEX ([Safety](#hidden-value)). | :material-shield-half-full:{ .status } Limited | `a18_a_position_on_an_unlisted_dex_stops_deposits_and_never_the_key` |
| A19 | Never free the cash for redemptions, or disappear. | A new key, installed immediately, frees the cash ([Redemptions](redemptions.md#late-redemptions)). | :material-shield-alert-outline:{ .status } Accepted | `a19_a_new_key_goes_in_while_a_redemption_is_overdue` |
| A20 | Push a mark price up at a settle to take a fee on a false gain. | The high-water mark stops a second fee on the same gain ([Prices](pricing.md#mark-price-manipulation)). | :material-shield-alert-outline:{ .status } Accepted | none |
| A21 | Raise a fee rate, so earlier gains or past time pay the new rate. | Nobody can raise a vault's fees ([Fees](fees.md#fees-cannot-be-raised)). | :material-shield-check:{ .status } Stopped | `a21_the_fee_can_only_be_decreased` |
| A46 | Settle late or often to change the management fee. | The fee counts the seconds since the last settle, not the settles ([Fees](fees.md#management-fee)). | :material-shield-check:{ .status } Stopped | `a46_the_management_fee_counts_seconds_not_settles` |
| A47 | Free a redemption's cash slowly, so its shares pay the management fee for longer. | The fee [stops one hour after a redemption falls due unpaid](fees.md#management-fee). | :material-shield-check:{ .status } Stopped | `a47_no_management_fee_while_a_redemption_is_late` |
| A48 | Leave a dust redemption that no pull can fill, so the management fee stops. | Settle [pulls a dust redemption like any other](../reference/vault.md#plan). | :material-shield-check:{ .status } Stopped | `a48_a_dust_redemption_gets_its_pull_like_any_other` |
| A22 | Lower the high-water mark, or wash a redemption below it, so the fee starts sooner. | Nobody can set the high-water mark, it never goes down, and each batch's spread scales it proportionally ([Fees](fees.md#performance-fee)). | :material-shield-check:{ .status } Stopped | `a22_a_wash_redemption_below_the_mark_never_shrinks_the_recovery`, `the_high_water_mark_never_falls` in `tests/test_invariants.py` |
| A24 | Keep the old key after a stop, or make each new agent a user. | A stop installs a fresh address, and the vault refuses an agent that is a user. A send to the live agent changes nothing, because the vault never adds it again ([Stops](#stops)). | :material-shield-half-full:{ .status } Limited | `a24_a_stop_installs_a_fresh_address_on_hypercore`, `a24_an_agent_that_is_a_hypercore_user_or_zero_is_refused` |
| A25 | Claim the replacement address first, as a user or as another account's agent, so the stop fails. | The vault still forgets the key, a guardian checks `extraAgents` or `userRole` and stops again, and the owner can install a privately generated key with `approve_agent` ([Safety](#stops)). | :material-shield-half-full:{ .status } Limited | `a25_a_stop_holds_when_a_thief_takes_the_candidate` |
| A50 | Name the new agent's address as an agent of another account first, so HyperCore refuses `approve_agent`. | The owner keeps the address private until the call lands, and the OMS checks `userRole` ([Stops](#stops)). | :material-shield-half-full:{ .status } Limited | none |
| A26 | Leave a position on an unlisted DEX, so a check stops each new agent. | `check_dex` stops deposits only, so the next agent closes the position ([Stops](#stops)). | :material-shield-check:{ .status } Stopped | `a26_what_an_old_key_left_never_stops_the_new_key`, `a26_a_hold_above_total_does_not_block_settle` |

**Owner Safe**

| # | Attack | Defence | Status | Test |
|---|---|---|---|---|
| A29, A30, A31 | Take the owner Safe, then propose a harmful change, remove the guardians, or install an agent key or a guardian of their own. | A stolen Safe is a compromise of the vault, and risky raises wait the timelock ([Safety](#owner-and-guardians)). | :material-shield-alert-outline:{ .status } Accepted | `a29_guardian_cancels_a_harmful_change`, `a32_the_owner_removes_a_hostile_guardian_at_once`, `a31_the_owner_installs_an_agent_in_one_call` |
| A23 | Raise a risky setting and use it before holders can redeem. | The timelock is longer than the redemption wait ([Safety](#timelock)). | :material-shield-half-full:{ .status } Limited | `a23_a_redemption_on_the_proposal_day_is_paid_before_the_change` |
| A40 | Make the instant changes: a cut, or a raise of the deposit limit. | The fee recipient is fixed, and a cut sells nothing ([Safety](#timelock)). | :material-shield-half-full:{ .status } Limited | `a40_the_fee_recipient_is_fixed_at_deploy`, `a40_a_limit_cut_sells_nothing` |
| A43 | List a HIP-3 DEX whose collateral is not USDC. | A listing after `create` [waits the timelock](#timelock). A DEX listed in `create` does not wait, so the deployer checks its collateral first. | :material-shield-half-full:{ .status } Limited | `a43_a_dex_is_listed_after_the_timelock_and_never_dropped` |
| A44 | As a HIP-3 deployer, push the oracle or halt the markets. | Guardians [judge the deployer during the timelock](#timelock). | :material-shield-alert-outline:{ .status } Accepted | none |

**Guardians**

| # | Attack | Defence | Status | Test |
|---|---|---|---|---|
| A32 | Stop the vault or cancel every change, or stop one second before a settle so that a friend's waiting deposit skips it. | The owner removes the guardian immediately, so a timed stop works about once, and claims go on during a stop ([Safety](#owner-and-guardians)). | :material-shield-half-full:{ .status } Limited | `a32_the_owner_removes_a_hostile_guardian_at_once` |

**Deployers**

| # | Attack | Defence | Status | Test |
|---|---|---|---|---|
| A27 | Use a share policy that refuses redemptions. | Nothing checks the policy after the request ([Safety](#share-policy)). | :material-shield-half-full:{ .status } Limited | `a27_a_policy_that_drops_a_holder_never_holds_money_already_asked_for` |
| A28 | Deploy changed code with a trap in it. | The factory deploys only the [published code hash](../reference/factory.md). | :material-shield-check:{ .status } Stopped | `a28_factory_refuses_other_code` |

**Outsiders**

| # | Attack | Defence | Status | Test |
|---|---|---|---|---|
| A1 | Push a thin mark price down at the settle, then deposit cheap. | The OMS keeps each name small against its market, and the deposit limit caps the deposit ([Prices](pricing.md#mark-price-manipulation)). | :material-shield-half-full:{ .status } Limited | none |
| A2 | Push a mark price up at the settle, then redeem high. | The OMS keeps each name small against its market, and the vault pays redemptions only from HyperEVM cash ([Prices](pricing.md#mark-price-manipulation)). | :material-shield-half-full:{ .status } Limited | none |
| A3 | Settle just after a fast move, before the mark prices follow. | The keeper settles within seconds, and the spread covers a small move. If the mark prices are 0.15% behind, a $1,000,000 deposit gains about $1,000 ([Prices](pricing.md#share-price-and-spread)). | :material-shield-half-full:{ .status } Limited | `a3_the_holders_keep_the_whole_spread` |
| A4 | Request when the settle price is nearly known. | The cutoff and the redemption wait ([Deposits](deposits.md#request-cutoff)). | :material-shield-check:{ .status } Stopped | `a4_a_request_near_the_settle_joins_the_next_batch`, `a4_a_resume_inside_the_cutoff_reverts` |
| A5 | Gift USDC to a new vault, so the share price becomes absurd. | The factory's seed deposit ([Prices](pricing.md#gifts)). | :material-shield-check:{ .status } Stopped | `a5_a_gift_to_a_new_vault_moves_the_price_by_the_gift` |
| A6 | Send thousands of tiny requests, so settle runs out of gas. | Settle's gas does not grow with the requests ([Settings](../reference/settings.md#fixed-rules)). | :material-shield-check:{ .status } Stopped | `a6_the_largest_settle_over_8_hip3_dexes_fits_a_small_block` |
| A7 | Add redemptions before each settle, so a batch never has its cash. | A waiting batch takes no new requests ([Redemptions](redemptions.md#redemption-wait)). | :material-shield-check:{ .status } Stopped | `a7_a_batch_that_waits_takes_no_new_requests` |
| A8 | Use an address that USDC blocks, so every redemption payment fails. | Each controller claims alone ([Redemptions](redemptions.md#claims)). | :material-shield-check:{ .status } Stopped | `a8_a_blocked_controller_fails_only_its_own_claim` |
| A9 | Gift USDC just before a settle to move the price. | The gift goes to every holder ([Prices](pricing.md#gifts)). | :material-shield-check:{ .status } Stopped | `a9_a_gift_raises_the_value_for_every_holder` |
| A10 | Request for another controller, so its claim lands unasked. | Only the controller or its operator requests ([Redeem](../guides/deposit.md#5-redeem)). | :material-shield-check:{ .status } Stopped | `only_the_controller_or_its_operator_requests_for_it` |
| A49 | Steal the allowlist's adder key, then add wallets that never passed KYC. | An adder can only add, and cannot add back a wallet that the owner removed. The deposit limit caps the deposits, and the owner Safe removes the wallets and the adder ([Safety](#share-policy)). | :material-shield-half-full:{ .status } Limited | `a49_an_adder_only_adds_and_the_owner_removes` |
| A33 | Call a check to stop a healthy vault. | `check_dex` fires only on the vault's own position, and never stops the key ([Safety](#hidden-value)). | :material-shield-check:{ .status } Stopped | `a33_a_gift_on_another_dex_never_stops_the_vault` |
| A34 | Make the vault sell, with a call or by leaving a redemption unpaid. | The vault [places no orders](redemptions.md#redemption-wait). | :material-shield-check:{ .status } Stopped | `the_vault_places_no_orders` in `tests/test_invariants.py` |
| A39 | Borrow against shares just before a loss shows. | A lender lends at a loan-to-value of 62.5% or lower, which covers an hour of losses ([Lending](pricing.md#lending)). | :material-shield-half-full:{ .status } Limited | none |

**Holders**

| # | Attack | Defence | Status | Test |
|---|---|---|---|---|
| A11 | A large redemption makes its whole hour wait for cash. | Early pulls, and the manager frees the rest ([Redemptions](redemptions.md#late-redemptions)). | :material-shield-alert-outline:{ .status } Accepted | `a11_a_later_redemption_waits_behind_a_stuck_one` |
| A12 | Send shares to a person who failed KYC, who then redeems them. | The policy checks each deposit and redemption request ([Safety](#share-policy)). | :material-shield-check:{ .status } Stopped | `a12_shares_move_freely_and_a_redemption_request_checks_the_policy` |
| A13 | Deposit after a loss and get the recovery with no fee. | One high-water mark for the whole vault ([Fees](fees.md#shared-high-water-mark)). | :material-shield-alert-outline:{ .status } Accepted | none |
| A14 | Pay a fee on a gain that later shrinks. | The high-water mark stops a second fee on the same gain ([Fees](fees.md#shared-high-water-mark)). | :material-shield-alert-outline:{ .status } Accepted | `fee_is_taken_at_settle_against_the_high_water_mark` |
| A45 | Pay the management fee for time before the deposit is priced. | A waiting deposit is not in the value when settle takes the fee ([Fees](fees.md#management-fee)). | :material-shield-check:{ .status } Stopped | `a45_a_depositor_pays_the_management_fee_only_from_the_fill` |
| A41 | Claim for a pooling contract that then credits no user. | The contract must count its own balances. | :material-shield-alert-outline:{ .status } Accepted | `anyone_claims_into_the_controller` |

**Hyperliquid**

| # | Attack | Defence | Status | Test |
|---|---|---|---|---|
| A35 | Validators delist a market at a chosen price, or pause the bridge. | Settle reads no market, skips pulls while USDC is paused or blocks the vault, and a refused push moves nothing ([Safety](#known-limits)). | :material-shield-alert-outline:{ .status } Accepted | `a35_a_push_that_circle_refuses_leaves_the_cash_to_pay_redemptions`, `a35_a_paused_usdc_skips_pulls` |
| A36 | A pull fails on HyperCore with no error. | The pull runs again next settle ([Redemptions](redemptions.md#how-cash-moves)). | :material-shield-check:{ .status } Stopped | `a36_a_refused_pull_moves_nothing` |
| A37 | Auto-deleveraging closes a profitable position. | The value reads the account as it is ([Safety](#known-limits)). | :material-shield-alert-outline:{ .status } Accepted | none |
| A38 | A settle reads the value while a transfer is in flight. | Settles are an hour apart, and the vault trusts Circle to credit a push in time ([Redemptions](redemptions.md#how-cash-moves)). | :material-shield-alert-outline:{ .status } Accepted | none |

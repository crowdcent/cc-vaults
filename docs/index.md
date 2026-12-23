# cc-vaults

`cc-vaults` is a vault framework written in Vyper for Hyperliquid (HyperEVM and HyperCore). You deposit USDC and get vault shares in return. The manager trades the USDC on Hyperliquid (HyperCore) with an agent key (also called an API key) and cannot withdraw USDC.

!!! warning "Not audited"
    This code is not audited. Do not use or deploy vaults with money you can't afford to lose.

## How it works

Once an hour, the vault settles its share price (from its combined value on HyperCore and HyperEVM) for the waiting deposit batch and every due redemption batch, moving any necessary USDC. Anyone can run or check each `settle()` onchain. Anyone can call `claim` to finalize a deposit or redemption after its settle (so a keeper can claim for everyone).

![The only paths that USDC can take between you, the vault and HyperCore](assets/figures/money.excalidraw.svg)

The blue arrows show USDC paths. Waiting deposits and unclaimed redemptions sit in the vault contract on HyperEVM. The agent key trades the USDC inside the HyperCore account, but only `settle()` moves USDC between the vault contract and that account. HyperCore refuses every send out of the account that the agent key signs, so a stolen key cannot send USDC out. It can still lose USDC in bad trades, overpay an accomplice in a trade, or try to hide USDC from the value (see [Safety](concepts/safety.md#agent-key)).

### Request, settle, claim

Every deposit and every redemption has three steps, as in [ERC-7540](https://eips.ethereum.org/EIPS/eip-7540), the vault's standard.

![You request, a keeper settles once an hour and claims for you](assets/figures/request-settle-claim.excalidraw.svg)

A deposit request is priced at the next settle, unless the request comes within [`CUTOFF`](concepts/deposits.md#request-cutoff) of the next one. A redemption request joins the batch of the first clock hour after `redeem_wait` has passed. A keeper can claim for you into your wallet or you can claim for yourself, to another address or in parts.

### Settle

Settle values the vault, takes the fees, and sets one price per share. In order: it sells the deposit batch its shares at that price plus the spread, pays each due redemption batch whose cash is on HyperEVM at that price minus the spread, and then moves USDC between HyperEVM and HyperCore. Cash always moves last and normally lands within about a second, long before the next settle.

### Example

Imagine a $10M vault with a 20% performance fee, no management fee and a fixed 5 bps spread on each deposit and redeem. Prices are constant between steps unless stated otherwise. The figure shows who owns the vault's value after each step and the USDC that is moved by `settle()` in each step.

--8<-- "docs/assets/figures/loop.svg"

**Start.** The vault has 10,000,000 shares and a value of $10,000,000, all in the HyperCore perp account. Alice holds 1,000,000 of the shares (10%). The price and the high-water mark are $1.00.

**1. Bob deposits.** At 10:20 Bob requests a deposit of $1,000,500. His USDC waits outside the value. The 11:00 settle reads $10,000,000, so the price is $1.00 and there is no fee. Bob's batch pays $1.00 × 1.0005 = $1.0005 and gets 1,000,000 shares. The value is now $11,000,500 on 11,000,000 shares. The $500 spread stays with the holders, and it lifts the price and the high-water mark.

**2. The fee.** The vault gains from mark prices, and the 12:00 settle reads $12,100,000, a price of $1.10. That is about $0.09995 above the high-water mark, so the fee is 20% of that gain, about $0.01999 a share or $219,900. Settle pays it as 203,609.40 new shares. The price after the fee and the new high-water mark are about $1.080009 ([Performance fee](concepts/fees.md#performance-fee)).

**3. Alice redeems.** At 12:30 Alice requests a redemption of 1,000,000 shares. Her batch is due at 13:00 a week later, and her money stays in the vault until then. On that day the 11:00 settle pulls $1,079,469.09 × 1.01 = $1,090,263.78. At 13:00 the redemption price is $1.080009 × 0.9995, about $1.079469. The cash covers the $1,079,469.09, so settle fills the batch, sets the USDC aside as unclaimed redemptions and pushes the $10,794.69 left over back to the perp account. If a due batch stays short, it waits until the manager frees the cash ([Redemptions](concepts/redemptions.md)).

## Glossary

| Term | Meaning |
|---|---|
| **Agent key** | The key that places orders for the HyperCore account from the manager's order management system (OMS) |
| **Batch** | The requests on one side that one settle prices together |
| **Cash** | HyperEVM USDC less waiting deposits and unclaimed redemptions |
| **Guardian** | An address that can stop trading and deposits and cancel a pending change |
| **High-water mark** | `high_water_mark()`, the price per share above which settle takes the performance fee |
| **Listed DEX** | A HIP-3 perp DEX that the agent may trade on. A HIP-3 DEX is a perp DEX with its own margin, separate from perp DEX 0, the main perp exchange, which is always allowed |
| **Mark price** | Hyperliquid's price for a perp market. HyperCore values open positions at mark prices, so they set the vault's value |
| **Owner** | A Safe that changes settings, installs the agent and adds or removes guardians ([Roles](concepts/safety.md#roles)) |
| **Price** | The vault's NAV per share: the value per share at a settle (after fees) |
| **Pull** | Settle's move of USDC from HyperCore to HyperEVM |
| **Pull cap** | The most that one pull may take from spot or from one perp DEX (set by `PULL_LEVERAGE`) |
| **Push** | Settle's move of spare USDC from HyperEVM to HyperCore |
| **Redemption wait** | The least time from a redemption request to its due hour (set by `redeem_wait`) |
| **Stop** | `stop(salt)`, which ends trading and deposits, or a check or a settle with a price near zero, which end deposits only. Anyone can run the check, `check_dex`, when the vault holds a position on a perp DEX that it does not list. The owner reopens deposits with `resume()` and restarts trading with a new agent key |
| **Unclaimed** | A request that a settle has priced (a deposit) or filled (a redemption) and that nobody has claimed yet. An unclaimed deposit is vault shares and an unclaimed redemption is USDC, and the vault contract holds both. ERC-7540 calls it claimable. `unclaimed_redemptions()` holds the USDC total |
| **Value** | The sum of all the vault's net positions and USDC, less waiting deposits and unclaimed redemptions |

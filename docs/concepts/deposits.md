# Deposits

A deposit request waits for the next `settle()`, which prices the shares of every deposit in that batch at a single price for everyone. These rules are designed to stop a depositor from choosing a price that may take value from existing holders. A [deposit limit](safety.md#agent-key) can be set to halt deposits beyond a certain vault TVL.

## Request cutoff

Anyone can read the HyperCore mark prices a block before a settle, so if a deposit could still join the batch for that block, Mallory would deposit only when the next price was low. For example, a $5,000,000 vault is long BTC at 3x leverage, a $15,000,000 position. BTC rises 0.5% on other exchanges before the HyperCore mark prices follow suit, so the vault is really worth $5,075,000. A $1,000,000 deposit priced in the settle transaction gets 999,500 shares at $1.0005. When the mark prices catch up, those shares are worth $1,012,078 and Mallory has taken $12,078 from the holders.

To stop this, a deposit request in the last `CUTOFF` (5 minutes) before a settle must wait an additional batch after that settle. Mallory commits before anyone can know the mark prices at the settle and cannot cancel unless [deposits are stopped](#stopped-deposits).

--8<-- "docs/assets/figures/hour.svg"

The cutoff counts from the time the next settle can first run, an hour after the last one, not from the time it really runs. A deposit request in the same transaction as a settle, after `settle()`, joins the next batch. In this timeline the 11:00 settle runs 20 minutes late:

--8<-- "docs/assets/figures/late.svg"

At 11:10 Erin can read the price that a settle would set, so her deposit waits for 12:20.

## Stopped deposits

While deposits are stopped, new deposit requests revert, settle does not price the waiting batch, and each depositor can take the USDC back with `cancel_deposit`. Deposits stop after a [stop](safety.md#stops), a settle with a price near zero, or a [`check_dex`](safety.md#hidden-value) call that finds a position on a DEX the vault doesn't list.

The owner reopens deposits with `resume()`, which reverts from 5 minutes before a settle is due until that settle runs. Without that, Mallory could leave a deposit waiting through a stop, keep it when mark prices lag a rise and cancel it when they lag a fall ([example](safety.md#owner-and-guardians)).

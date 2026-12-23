# Redemptions

You request a redemption, wait `redeem_wait`, and can claim at the vault share price of the settle that fills the redemption. Most of the vault's cash is in positions on HyperCore, and the vault can't place orders itself, so the manager uses the wait to free the cash, while `settle()` pulls it to HyperEVM.

## Redemption wait

Your shares join the batch of the first clock hour after `redeem_wait` has passed. Until a settle fills that batch, they still take part in gains, losses and fees. You can't cancel a redemption request.

An address can have one waiting redemption at a time. A second request adds to it if both come due in the same hour, but reverts if not.

--8<-- "docs/assets/figures/redemptions.svg"

If the price rises more than 1% in the last hour, the batch can be short and fill an hour late. Nobody can intentionally make it short by adding to it at the last minute because every new request waits the full `redeem_wait`.

## Claims

Once your batch fills, your USDC is set aside for you. Anyone can call `claim(controller)`, which only ever pays the controller, so a keeper can claim for everyone.

## How cash moves

Only `settle()` moves cash between HyperEVM and HyperCore, and only after it sets the prices. It pulls the cash for redemptions due within 2 hours, plus 1% in case the price rises before they fill. If HyperEVM holds over 1% more than that, it pushes the surplus back to HyperCore.

Pulls come from spot first, then DEX 0, then each listed HIP-3 DEX. In unified mode they come only from spot. If HyperCore refuses a pull or a push, nothing moves and the next settle tries again.

The pull is late on purpose, so the cash keeps earning until it's needed.

### Pull caps

A redemption shouldn't raise the leverage of the holders who stay, so each pull stops at the pull cap. Say a $10,000 vault holds $20,000 of positions, and Alice redeems 80%. HyperCore would let $8,000 leave, and Carol would be left with $2,000 behind $20,000 of positions, at 10x. With `PULL_LEVERAGE` at 3x, the pulls stop at about $3,333, and the rest waits until the manager sells.

The cap doesn't keep leverage the same. The manager does that by closing positions in proportion to the redemption.

## Late redemptions

If the manager doesn't free the cash, the redemption waits. Batches fill oldest first and never in part, so a short batch holds up the ones behind it. Each settle pulls whatever is free, and the management fee stops for the whole vault an hour after the due hour.

If the manager disappears, the owner installs a new key immediately, with no timelock ([Replace the agent key](../guides/run.md#replace-the-agent-key)). The new manager sells enough to free the cash, the next settle pulls it, and the one after pays the batch.

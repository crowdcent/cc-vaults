# Prices

Each hourly settle works out the vault's value and sets one price per share. If that price is too low, a depositor takes value from the holders. If it's too high, a redeemer does.

## Calculating the vault's value

The value is everything the holders own that the vault can see. It can never go below 0:

| Place | In the value | Example |
|---|---|---|
| USDC on HyperEVM, gifts included | + | $1,250,000 |
| Waiting deposits, which still belong to the depositors | − | −$1,000,000 |
| Unclaimed redemptions | − | −$200,000 |
| HyperCore spot USDC | + | $0 |
| Account value on perp DEX 0 and each listed HIP-3 DEX | + | $9,950,000 |
| **Value** | | **$10,000,000** |

The vault can't see an unlisted DEX, a HyperCore vault, sub-accounts or spot tokens ([Hidden value](safety.md#hidden-value)).

An account that has lost more than its margin counts as negative. The exception is a HIP-3 DEX in standard mode, which counts as $0, because its losses can't reach the rest of the vault. The OMS should let liquidation close a DEX like that, because any USDC sent there fills the hole first.

## Share price and spread

The price is the value per share after fees. Deposits pay 5 bps more and redemptions get 5 bps less: at $1.00, a depositor pays $1.0005 and a redeemer gets $0.9995. The difference stays with the holders.

## Mark price manipulation

Mallory could push the mark price of a thin market and call `settle()` in the same block. Say a $10,000,000 vault holds $1,500,000 in that market, and she pushes it 4%. The share price moves 0.6%.

- **Push down and deposit.** Her $1,000,000 deposit buys cheap shares, and she takes about $5,000 from the holders when the mark price recovers.
- **Push up and redeem.** Redeeming 1,000,000 shares pays her about $6,000 too much. She can't go much bigger, because the vault keeps little extra cash ready, and a batch that is short waits for a later settle.
- **Push up and take a fee.** The manager is often the fee recipient too. With a 20% performance fee and the price at the high-water mark, settle takes $12,000 on a gain that isn't real. Holders pay no more performance fees until the price passes the new high-water mark, but they don't get the $12,000 back.

So the OMS keeps each position small against its market.

## Gifts

Anyone can send USDC to the vault, and the value counts it. It doesn't pay to do this. If Mallory owns 1% of a $10,000,000 vault and gifts $100,000, her shares gain $1,000 and she loses $99,000.

An empty vault would be different. If the first depositor held a tiny fraction of a share, a $2 gift could set the price to $2,000,001, and the next depositor would get almost nothing. So the factory makes a seed deposit of at least $10 when it creates the vault, and those shares can never be redeemed.

## Lending

A lending market such as Morpho prices shares with `convertToAssets`, which only changes when the vault settles. So its price can be an hour old, or older if settles stop. Check `last_settle()` if that matters.

Say a $1,000,000 vault at 3x loses $300,000 when the market falls 10% at 10:10. Until the 11:00 settle, its shares still read $1,000,000. At a 62.5% loan-to-value, Mallory can borrow $625,000 against shares now worth $700,000, and the lender is covered. At 77% she can borrow $770,000, and the lender loses $70,000. So lend at 62.5% or lower.

A liquidator has to redeem the shares and wait at least `redeem_wait` for the USDC. In a KYC vault, they must also be on the allowlist.

# Fees

A vault can charge a performance fee and a yearly management fee. Each hourly settle takes the fees before it prices deposits and redemptions, so Bob never pays a fee on gains made before he joined. Both fees are paid to the fee recipient as new vault shares, less the protocol's cut if the [factory](../reference/factory.md#deploy-steps) sets one.

## Performance fee

The performance fee (`FEE`, at most 50%) is a share of the gain above the **high-water mark**, which starts at $1.00. After a fee, the high-water mark moves up to the price after the fee. It never goes down and nobody can set or change it manually.

With a 20% fee, a price of $1.10 pays $0.02 a share, and the high-water mark moves to $1.08. If the price falls to $1.05 and climbs back to $1.08, there is no fee.

The spread on deposits and redemptions also lifts the price a little. Settle scales the high-water mark by the same ratio, so nobody pays a fee on the spread. A USDC gift does count as a gain.

### Shared high-water mark

The whole vault shares one high-water mark, so the performance fee isn't exact for each holder:

- **A gain that later shrinks.** Alice joins at $1.00 and pays a $0.02 fee when the price reaches $1.10. If she redeems at $1.05, a fee measured then would have been $0.01.
- **A deposit below the high-water mark.** Bob joins at $0.80 after a drop, and the price climbs back to $1.00. He gains 25% and pays no fee.

## Management fee

The management fee (`MANAGEMENT_FEE`, at most 5% a year) is charged for the seconds since the last settle (on the lower of the value now and the value at the last settle). A $1,000,000 vault at 2% pays about $2.28 an hour. If nobody settles for a day, the next settle would take about $54.79, the same as 24 hourly settles.

Management fees lower the price, but not the high-water mark, so gains have to make up the management fee before the performance fee starts again. A waiting deposit doesn't pay a fee, but a waiting redemption (during `redeem_wait`) does, because its shares are still in the vault. However, if a redemption is still unpaid an hour after it falls due, the management fee stops for the entire vault until that redemption is properly filled.

## Fees cannot be raised

The owner can lower a vault's fees, but never raise them. A manager who wants a higher fee must deploy a new vault. The fee recipient is also fixed at deploy and cannot be changed. If its key is lost, the owner can only cut both fees to 0.

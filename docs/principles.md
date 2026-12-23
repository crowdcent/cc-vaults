# Vault Principles

1. **One price per `settle()` (always after a request is made).** Nobody can trade at an exact price they can see when they commit to deposit or redeem.
2. **Only `settle()` can move USDC between HyperEVM and HyperCore (always after the price is set).** Because cash lands within about a second between HyperEVM and HyperCore and a settle can't value cash in non-atomic transit.
3. **A settle can only fill a redemption when cash is on HyperEVM.** When a redemption is filled, its USDC can always be claimed immediately.
4. **No action should be able to move value from one holder to another person.** Only legitimate mark price movements, trading costs, and fees lower the value.

## User stories

### Depositor and redeemer

1. I deposit USDC and get vault shares at the next hourly price plus the spread, the same price as my whole batch, and nobody sees that price before they commit.
2. I can check every price onchain, its HyperCore parts and each fee.
3. I ask to redeem and get USDC at the first hourly price after `redeem_wait`. My shares stay in the vault until then.
4. While deposits are stopped, I can take back a waiting deposit. Otherwise, deposits cannot be canceled.
5. Nobody who runs the vault can withdraw my money or stop a redemption I have requested. A higher pull cap or a new DEX waits long enough for me to redeem first.
6. I never have to claim, because after a settle anyone can move my shares or USDC into my own address. I can also claim through the standard `deposit` or `mint`, or assign another address to request and claim for me.

### Manager

7. An order management system (OMS) trades on perp DEX 0 and the listed HIP-3 DEXes with an agent key that cannot withdraw. Cash generally leaves the margin only just before a redemption is due.
8. We can run a long and short portfolio of hundreds to thousands of perp names on perp DEX 0 and the listed HIP-3 DEXes, rebalanced as often as daily.
9. We earn a performance fee only on gains above the high-water mark, and a management fee only for the time the money is in the vault.
10. Another manager can launch their own vault from the factory with their own share policy, fees and limits, under the same fixed rules.

### Guardian and Owner

11. Any guardian can stop deposits and trading immediately. Trading restarts only when the owner installs a new key and deposits restart only when the owner reopens them.
12. Anyone can stop deposits while the vault holds a position on a DEX it does not explicitly list.
13. Another redemption never raises the vault's leverage past the `PULL_LEVERAGE` cap.
14. If the manager does not free the cash for my redemption, it waits. If the manager disappears, the owner installs a new key, and the new manager frees the cash.
15. A fee cut, a lower `PULL_LEVERAGE` cap, any change of the deposit limit, a new key and a guardian change start immediately. A higher `PULL_LEVERAGE` cap and a new DEX wait the timelock, and nobody can ever raise a fee.

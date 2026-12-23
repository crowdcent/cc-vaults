"""The amount of each pull, on random HyperCore accounts. Each example gives a new vault
any spot balance and any perp accounts, settles once with a redemption due soon, lets
CoreSim run the pulls, and checks what moved."""

import os
from typing import NamedTuple

import pytest
from helpers import (
    ALICE,
    SCALE,
    SPREAD,
    USDC,
    deposit,
    install_sim,
    logs,
    make_vault,
    pulls,
    request_redeem,
    to_due,
)
from hyper_vyper.testing import SPOT_DEX
from hypothesis import event, given, settings
from hypothesis import strategies as st

RESERVE = 2 * USDC  # the vault leaves this on spot and on DEX 0


class Perp(NamedTuple):
    value: int
    margin_used: int
    ntl: int


@st.composite
def accounts(draw):
    """Spot, its hold, and DEX 0 with up to three HIP-3 DEXes, all of a similar size, so
    that many examples land near a limit. A DEX can be worth less than 0."""
    size = draw(st.sampled_from([10, 10**3, 10**5, 10**7, 10**10])) * USDC
    percent = st.integers(0, 100)
    spot = size * draw(st.integers(0, 400)) // 100
    hold = spot * draw(st.just(0) | percent) // 100
    perps = []
    for _ in range(draw(st.integers(1, 4))):
        equity = size * draw(percent) // 100
        ntl = equity * draw(st.integers(0, 1_200)) // 100
        value = equity * draw(st.just(100) | st.integers(-150, 120)) // 100
        perps.append(Perp(value, ntl * draw(percent) // 100, ntl))
    return spot, hold, perps


@pytest.mark.parametrize("mode", [1, 2])
@settings(
    max_examples=int(os.environ.get("FUZZ_EXAMPLES", "40")),
    deadline=None,
    database=None,
)
@given(
    account=accounts(),
    limit=st.sampled_from([10_000, 30_000, 100_000]),
    percent=st.integers(1, 100),
)
def test_a_pull_takes_all_the_spare_cash_and_no_margin(mode, account, limit, percent):
    spot, hold, perps = account
    sim = install_sim()
    try:
        dexes = range(1, len(perps))
        for dex in dexes:
            sim.add_perp_dex(dex)
        sim.publish()
        own = [3_000, 5_000_000 * USDC, limit, 0]
        vault = make_vault(sim, mode=mode, dexes=dexes, settings=own).vault
        shares = deposit(sim, vault, ALICE, 1_000_000 * USDC) * percent // 100
        request_redeem(vault, ALICE, shares)
        to_due(sim, vault, ALICE, hours=1)
        sim.set_spot(vault, 0, spot * 100, hold=hold * 100)
        for dex, p in enumerate(perps):
            sim.set_perp(
                vault, dex, usd=p.value, pnl=0, margin_used=p.margin_used, ntl_pos=p.ntl
            )
        sim.publish()
        free = [sim.perp(vault, dex).free(dex) for dex in range(len(perps))]

        vault.settle()
        r_price = logs(vault, "Settled")[0].price * (10_000 - SPREAD) // 10_000
        cash = sim.usdc.balanceOf(vault.address)
        sim.advance()

        # HyperCore ran every pull, and the USDC arrived.
        asked = pulls(sim, status=None)
        taken = sum(amount for _, amount in asked)
        assert asked == pulls(sim)
        assert sim.usdc.balanceOf(vault.address) == cash + taken

        # What each source can spare, less the margin that the other DEXes lack. A loss on
        # a HIP-3 DEX stays there in standard mode.
        values = [
            p.value if mode == 2 or i == 0 else max(p.value, 0)
            for i, p in enumerate(perps)
        ]
        keep = [
            max(-(-p.ntl * 10_000 // limit), p.margin_used if mode == 2 else 0)
            for p in perps
        ]
        lack = sum(max(k - v, 0) for k, v in zip(keep, values))
        spare = [spot - hold - RESERVE]
        if mode == 1:
            free[0] -= RESERVE
            spare += [min(f, v - k) for f, v, k in zip(free, values, keep)]
        room = max(sum(max(s, 0) for s in spare) - lack, 0)
        due = shares * r_price // SCALE
        short = (
            max(-(-due * 101 // 100) - cash, 0) if r_price else 0
        )  # 1% for price moves
        assert taken <= min(short, room)
        assert taken >= min(short, room * 995 // 1_000 - len(spare))  # 0.5% for a tick

        # No pull lifts leverage over the limit.
        for dex, amount in asked:
            if dex != SPOT_DEX and amount:
                assert perps[dex].ntl * 10_000 <= limit * (perps[dex].value - amount)
        if mode == 2 and taken:
            total = spot + sum(values) - taken
            assert sum(p.ntl for p in perps) * 10_000 <= limit * total
            if min(values) < 0:
                event("a pull while a DEX is below 0")
        event("paid in full" if taken == short else "short")
    finally:
        sim.close()

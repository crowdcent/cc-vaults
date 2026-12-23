"""The vault in unified account mode, on CoreSim's unified rules. The state is
$11,080 of spot, $30,109 of ETH on DEX 0 worth $3,020, and $18,958 of XYZ on DEX 1
worth $1,895. The account is at 3.07x, and Bob owns 25%.
"""

from helpers import (
    AGENT,
    ALICE,
    BOB,
    ETH,
    SEED,
    USDC,
    XYZ_INDEX,
    account_leverage,
    add_hip3_dex,
    deposit,
    make_vault,
    pulls,
    request_redeem,
    settle,
    to_due,
)
from hyper_vyper.testing import SPOT_DEX


def make(sim, leverage):
    add_hip3_dex(sim)
    settings = [0, 5_000_000 * USDC, leverage, 0]
    vault = make_vault(sim, dexes=(1,), settings=settings, mode=2).vault
    assert vault.mode() == 2 and sim.account(vault).abstraction == 2
    return vault


def set_state(sim, vault, spot=11_079_691_000, dex0_pnl=8_964_000):
    """Set the state above. Each DEX's account value is its margin plus its
    unrealized P&L."""
    sim.set_spot(vault, 0, spot * 100)
    sim.set_perp(
        vault,
        dex=0,
        usd=3_010_908_000,
        pnl=dex0_pnl,
        margin_used=3_010_908_000,
        ntl_pos=30_109_080_000,
    )
    sim.set_perp(
        vault,
        dex=1,
        usd=1_895_810_000,
        pnl=-1_260_000,
        margin_used=1_895_810_000,
        ntl_pos=18_958_100_000,
    )
    sim.set_position(vault, ETH, szi=752_727)  # 7.52727 ETH at $4,000
    sim.set_position(vault, XYZ_INDEX, szi=189_581_000)  # 1,895.81 XYZ at $10
    sim.publish()


def setup(sim, leverage, **state):
    """Bob owns 25% of a $16,000 vault, which then holds the state above."""
    vault = make(sim, leverage)
    deposit(sim, vault, ALICE, 11_000 * USDC)
    bob = deposit(sim, vault, BOB, 4_000 * USDC)
    sim.set_perp(vault, dex=0, pnl=10**12)  # caps from a large value, then the state
    sim.publish()
    settle(sim, vault)
    set_state(sim, vault, **state)
    return vault, bob


def sell(sim, vault, bps):
    """The agent sells `bps` of each position. The sold part's margin and P&L move to
    spot, less 4.5 bps of its notional."""
    me = str(vault.address).lower()

    def left(x):
        return x - x * bps // 10_000

    for dex, market in ((0, ETH), (1, XYZ_INDEX)):
        szi, *rest = sim.live.positions[(me, market)]
        p = sim.perp(vault, dex=dex)
        freed = (
            p.account_value
            - left(p.account_value)
            - (p.ntl_pos - left(p.ntl_pos)) * 45 // 100_000
        )
        sim.set_position(vault, market, left(szi), *rest)
        sim.set_perp(
            vault,
            dex=dex,
            usd=left(p.usd),
            pnl=left(p.pnl),
            margin_used=left(p.margin_used),
            ntl_pos=left(p.ntl_pos),
        )
        sim.set_spot(vault, 0, sim.spot(vault)[0] + freed * 100)
    sim.publish()


def spot_asks(sim):
    """Each pull from spot that settle sent, applied or refused, in USDC."""
    return [usdc for dex, usdc in pulls(sim, None) if dex == SPOT_DEX]


def run(sim, vault, settles):
    """Settle `settles` times. No pull from spot asks more than spot holds."""
    for _ in range(settles):
        spot, seen = sim.spot(vault)[0] // 100, len(spot_asks(sim))
        settle(sim, vault)
        assert all(ask <= spot for ask in spot_asks(sim)[seen:]), (
            "a pull asked more than spot"
        )


def redemption_bob(sim, vault, shares):
    request_redeem(vault, BOB, shares)
    to_due(sim, vault, BOB, hours=2)


def test_a_push_lands_in_spot_and_counts_once(sim):
    """In unified mode Circle puts a push to DEX 0 in spot. The next settle reads
    the push once, in spot."""
    vault = make(sim, 30_000)
    deposit(sim, vault, ALICE, 9_000 * USDC)
    assert (
        sim.spot(vault)[0] == (SEED + 9_000 * USDC) * 100 and sim.perp(vault).usd == 0
    )
    settle(sim, vault)
    assert vault.last_value() == SEED + 9_000 * USDC


def test_a_loss_on_a_hip3_dex_lowers_the_value(sim):
    """In unified mode spot pays a HIP-3 loss past its margin, so XYZ at -$500
    lowers the value by $500 instead of reading as $0."""
    vault = make(sim, 30_000)
    deposit(sim, vault, ALICE, 9_000 * USDC)
    sim.set_perp(vault, dex=1, usd=-500 * USDC)
    sim.publish()
    settle(sim, vault)
    assert vault.last_value() == SEED + 8_500 * USDC


def test_a_key_at_4x_stops_the_pull_at_4x(sim):
    """On a 4x limit spot keeps $7,354: the $4,507 that DEX 0 lacks of its $7,527
    margin at 4x, the $2,845 that XYZ lacks, and the $2 reserve. The pull takes
    $3,707 and leaves the account under 4x. Bob's $3,997 waits for the manager."""
    vault, bob = setup(sim, 40_000)
    perps = [sim.perp(vault, dex=d) for d in (0, 1)]
    keep = sum(p.ntl_pos // 4 - p.account_value for p in perps) + 2 * USDC
    free = sim.spot(vault)[0] // 100 - keep
    redemption_bob(sim, vault, bob)
    run(sim, vault, 4)
    assert spot_asks(sim)[0] == free - free // 200  # less 0.5% for a tick
    assert (
        account_leverage(sim, vault) <= 4
        and vault.maxRedeem(BOB) == 0
        and vault.agent() == AGENT
    )


def test_spot_keeps_a_dex_deficit(sim):
    """On a 3x limit spot holds $17,000, and $9,000 of XYZ is worth -$1,000. Spot
    keeps XYZ's $3,000 margin, its $1,000 deficit and the $2 reserve, so Bob's
    $13,700 redemption waits and the account stays at 3x. Without the deficit the pull
    would take $1,000 more and leave the account at 3.9x."""
    vault = make(sim, 30_000)
    deposit(sim, vault, ALICE, 1_300 * USDC)
    bob = deposit(sim, vault, BOB, 13_700 * USDC)
    sim.set_spot(vault, 0, 17_000 * USDC * 100)
    sim.set_perp(vault, dex=0, usd=0)
    sim.set_perp(
        vault,
        dex=1,
        usd=2_000 * USDC,
        pnl=-3_000 * USDC,
        margin_used=3_000 * USDC,
        ntl_pos=9_000 * USDC,
    )
    sim.set_position(vault, XYZ_INDEX, szi=90_000_000)
    sim.publish()
    request_redeem(vault, BOB, bob)
    to_due(sim, vault, BOB, hours=2)
    run(sim, vault, 4)
    assert sim.perp(vault, dex=1).account_value == -1_000 * USDC
    assert vault.maxRedeem(BOB) == 0 and account_leverage(sim, vault) <= 3


def test_a_key_over_its_limit_pulls_only_after_the_manager_sells(sim):
    """The account is at 3.07x on a 3x limit, so nothing leaves and Bob waits. The
    manager sells 25%, and the pulls take $3,721 but not Bob's $3,997, because the
    account must also come down to 3x. After a sale of 3% of the rest, the pull
    takes $313 more, Bob is paid, and the account is at 2.98x."""
    vault, bob = setup(sim, 30_000)
    assert round(account_leverage(sim, vault), 2) == 3.07
    redemption_bob(sim, vault, bob)
    run(sim, vault, 3)
    assert sum(spot_asks(sim)) == 0 and vault.maxRedeem(BOB) == 0
    sell(sim, vault, 2_500)
    run(sim, vault, 2)
    assert vault.maxRedeem(BOB) == 0 and account_leverage(sim, vault) <= 3
    sell(sim, vault, 300)
    run(sim, vault, 2)
    assert vault.maxRedeem(BOB) == bob and account_leverage(sim, vault) <= 3


def test_unified_mode_never_sends_perp_dex_pulls(sim):
    """Spot holds $1,000, and DEX 0 shows $2,009 of profit that would leave in
    standard mode. In unified mode HyperCore refuses every perp DEX pull, so plan()
    and settle() ask only spot and leave perp DEX pulls at 0. That makes the shortfall
    visible to monitoring (`short > sum(pulls)`). A sale moves cash to spot, and the
    next settles pay Bob."""
    vault, bob = setup(sim, 100_000, spot=1_000 * USDC, dex0_pnl=2_008_964_000)
    redemption_bob(sim, vault, bob)
    p = vault.plan()
    assert p.short > sum(item.amount for item in p.pulls)
    assert dict(p.pulls)[0] == 0 and dict(p.pulls)[1] == 0
    run(sim, vault, 4)
    assert all(dex == SPOT_DEX for dex, _ in pulls(sim, None))
    assert vault.maxRedeem(BOB) == 0 and dict(vault.plan().pulls)[0] == 0
    sell(sim, vault, 5_000)
    run(sim, vault, 2)
    assert vault.maxRedeem(BOB) == bob


def test_a36_spot_keeps_what_hypercore_will_move_onto_a_dex(sim):
    """$20,000 of XYZ at 2x uses $10,000 of margin, and a loss leaves the DEX worth
    $8,000. The 3x limit needs only $6,667 there, but HyperCore will move $2,000 of
    spot onto the DEX. The move lands before the pull, and the pull still lands,
    because spot kept the $2,000."""
    vault = make(sim, 30_000)
    deposit(sim, vault, ALICE, 4_000 * USDC)
    bob = deposit(sim, vault, BOB, 14_000 * USDC)
    sim.set_spot(vault, 0, 10_000 * USDC * 100)
    sim.set_perp(vault, dex=0, usd=0)
    sim.set_perp(
        vault,
        dex=1,
        usd=10_000 * USDC,
        pnl=-2_000 * USDC,
        margin_used=10_000 * USDC,
        ntl_pos=20_000 * USDC,
    )
    sim.set_position(vault, XYZ_INDEX, szi=200_000_000)
    sim.publish()
    request_redeem(vault, BOB, bob)
    to_due(sim, vault, BOB, hours=2)
    sim.advance(seconds=3_600)
    vault.settle()
    sim.set_spot(vault, 0, 8_000 * USDC * 100)  # HyperCore's move onto XYZ
    sim.set_perp(vault, dex=1, usd=12_000 * USDC)
    sim.publish()
    sim.advance()
    free = 7_998 * USDC
    assert pulls(sim) == [(SPOT_DEX, free - free * 50 // 10_000)]

"""Shared setup for the vault tests on CoreSim."""

import math
from dataclasses import dataclass

import boa
from contracts import blocked_usdc
from eth_abi import encode
from eth_utils import keccak
from hyper_vyper.testing import SPOT_DEX, CoreSim, Policy
from hyper_vyper.testing import _precompiles as pc

from src import factory as factory_code
from src import vault as vault_code

USDC = 10**6
HYPE = 10**8
SCALE = 10**30
DOLLAR = 10**18
DAY = 86_400
PERIOD = 3_600
YEAR = 31_536_000  # the management fee's year
WAIT = 7 * DAY  # the test vault's `redeem_wait`
TIMELOCK = 14 * DAY  # the test vault's `timelock`
WALK = 12  # redemption hours one settle fills
CUTOFF = 300
SPREAD = 5
BTC, ETH, DOGE = 0, 1, 173
XYZ_INDEX = 10_000  # the read index of market 0 on HIP-3 DEX 1
ZERO = "0x" + "00" * 20
SALT = b"\x07" * 32  # a guardian's random salt for stop
DEAD = "0x000000000000000000000000000000000000dEaD"

FEE, DEPOSIT_LIMIT, PULL_LEVERAGE, MANAGEMENT_FEE = range(4)
ADD_DEX = 4
SETTINGS = [3_000, 5_000_000 * USDC, 30_000, 0]
SEED = 1_000 * USDC

OWNER = boa.env.generate_address("owner")
GUARDIAN = boa.env.generate_address("guardian")
AGENT = boa.env.generate_address("agent")
MANAGER = boa.env.generate_address("manager")
PROTOCOL = boa.env.generate_address("protocol")
ALICE = boa.env.generate_address("alice")
BOB = boa.env.generate_address("bob")
CAROL = boa.env.generate_address("carol")


@dataclass
class Deployed:
    vault: object
    factory: object


def install_sim():
    boa.reset_env()
    sim = CoreSim.install(chain_id=999, policy=Policy(unified_mode=True))
    info = encode(["(string,uint32,uint8,uint8,bool)"], [("BTC", 1, 5, 40, False)])
    sim.set_reply(pc.PERP_ASSET_INFO, info)
    # CoreSim gives every market 5 size decimals, so a price has 1 decimal.
    for market, px in ((BTC, 100_000 * 10), (ETH, 4_000 * 10), (DOGE, 1)):
        sim.set_price("mark_px", market, px)
        sim.set_price("oracle_px", market, px)
    sim.publish()
    sim.advance()
    return sim


def add_hip3_dex(sim):
    """HIP-3 DEX 1, with XYZ at $10 a coin."""
    sim.set_price("mark_px", XYZ_INDEX, 100)
    sim.set_price("oracle_px", XYZ_INDEX, 100)
    sim.add_perp_dex(1)
    sim.publish()


def create(sim, factory, sender=OWNER, **overrides):
    """Call factory.create from `sender`, who pays the seed, with the test vault's
    arguments and `overrides` by name. Return the vault's address."""
    args = {
        "vault_code": vault_code.compiler_data.bytecode,
        "name": "Test Vault",
        "symbol": "TEST",
        "owner": OWNER,
        "guardian": GUARDIAN,
        "fee_recipient": MANAGER,
        "policy": ZERO,
        "settings": SETTINGS,
        "dexes": [],
        "redeem_wait": WAIT,
        "timelock": TIMELOCK,
        "mode": 1,
        "seed": SEED,
    }
    args.update(overrides)
    sim.usdc.mint(sender, args["seed"])
    with boa.env.prank(sender):
        sim.usdc.approve(factory.address, args["seed"])
        return factory.create(*args.values())


def make_vault(
    sim,
    policy=ZERO,
    dexes=(),
    settings=SETTINGS,
    seed=SEED,
    mode=1,
    protocol_fee=0,
) -> Deployed:
    code = vault_code.compiler_data.bytecode
    factory = factory_code.deploy(keccak(code), protocol_fee, PROTOCOL)
    vault = vault_code.at(
        create(
            sim,
            factory,
            policy=policy,
            settings=settings,
            dexes=list(dexes),
            mode=mode,
            seed=seed,
        )
    )
    sim.activate(vault)  # the operator's HYPE send
    sim.set_hype(vault, HYPE)
    sim.publish()
    install_agent(vault, AGENT)  # the owner installs the first key after activation
    settle(sim, vault)  # the first settle sets the account mode
    for user in (ALICE, BOB):
        give_usdc(sim, vault, user)
    return Deployed(vault, factory)


def give_usdc(sim, vault, user, amount=1_000_000 * USDC):
    sim.usdc.mint(user, amount)
    with boa.env.prank(user):
        sim.usdc.approve(vault.address, 2**256 - 1)


def install_agent(vault, agent):
    with boa.env.prank(OWNER):
        vault.approve_agent(agent)


def request_deposit(vault, user, amount):
    with boa.env.prank(user):
        return vault.requestDeposit(amount, user, user)


def request_redeem(vault, user, shares):
    with boa.env.prank(user):
        return vault.requestRedeem(shares, user, user)


def redeem_and_wait(sim, vault, user, shares):
    """Request a redemption and let its wait pass with no settle. The next settle pulls
    its cash, and the one after fills it."""
    request_redeem(vault, user, shares)
    sim.advance(seconds=WAIT + PERIOD)


def to_due(sim, vault, user, hours=0):
    """Move to `hours` before the hour at which the user's redemption comes due."""
    due = (vault.redeem_request(user).batch - hours) * PERIOD
    sim.advance(seconds=due - boa.env.evm.patch.timestamp)


def settle(sim, vault):
    """Wait for the next settle, run it, and let HyperCore process its actions."""
    due = vault.last_settle() + PERIOD
    now = boa.env.evm.patch.timestamp
    sim.advance(seconds=max(due - now, 1))
    vault.settle()
    sim.advance()


def claim_shares(vault, user):
    with boa.env.prank(user):
        return vault.deposit(vault.maxDeposit(user), user, user)


def claim_cash(vault, user):
    with boa.env.prank(user):
        return vault.redeem(vault.maxRedeem(user), user, user)


def deposit(sim, vault, user, amount):
    """Request, settle and claim. Returns the shares."""
    request_deposit(vault, user, amount)
    settle(sim, vault)
    return claim_shares(vault, user)


def price(vault):
    """USDC per share at the last settle, as settle computes it."""
    return vault.last_value() * SCALE // vault.totalSupply()


def leverage(sim, vault, dex=0) -> float:
    """One perp DEX's notional over its account value: 0 with no positions, and
    unbounded for positions on a DEX worth nothing."""
    perp = sim.perp(vault, dex=dex)
    if perp.ntl_pos == 0:
        return 0
    return perp.ntl_pos / perp.account_value if perp.account_value > 0 else math.inf


def account_leverage(sim, vault) -> float:
    """Notional over spot and DEXes 0 and 1, with each DEX's signed value. In
    unified mode spot is the margin of every position and pays a DEX's deficit."""
    perps = [sim.perp(vault, dex=d) for d in (0, 1)]
    value = sim.spot(vault)[0] // 100 + sum(p.account_value for p in perps)
    ntl = sum(p.ntl_pos for p in perps)
    return ntl / value if value > 0 else math.inf if ntl else 0


def pulls(sim, status="applied"):
    """(source DEX, USDC) of each pull to HyperEVM that ended in `status`. With
    None, every pull, applied or refused."""
    return [
        (e.args["source_dex"], e.args["amount_wei"] // 100)
        for e in sim.events
        if e.name == "send_asset"
        and e.args["destination_dex"] == SPOT_DEX
        and status in (None, e.status)
    ]


def logs(vault, name):
    """The logs of one event type from the vault's last call."""
    return [e for e in vault.get_logs() if type(e).__name__ == name]


def block_usdc(sim, *blocked, paused=False):
    """Swap in a USDC that has no approve, optionally pauses transfers, and
    refuses a transfer from or to each of `blocked`. Call this after the
    balances exist."""
    boa.env.set_code(sim.usdc.address, blocked_usdc.compiler_data.bytecode_runtime)
    token = blocked_usdc.at(sim.usdc.address)
    if paused:
        token.set_paused(True)
    for account in blocked:
        token.block_address(account)

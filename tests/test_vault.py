"""The vault on CoreSim: one test per user story, standard and setting checks, and the
attacks the vault stops. Attack numbers refer to the attack tables in docs/concepts/safety.md.
"""

import boa
import pytest
from eth.exceptions import Revert
from eth_abi import encode
from eth_utils import keccak
from helpers import (
    ADD_DEX,
    AGENT,
    ALICE,
    BOB,
    BTC,
    CAROL,
    CUTOFF,
    DAY,
    DEAD,
    DEPOSIT_LIMIT,
    DOLLAR,
    ETH,
    FEE,
    GUARDIAN,
    HYPE,
    MANAGEMENT_FEE,
    MANAGER,
    OWNER,
    PERIOD,
    PROTOCOL,
    PULL_LEVERAGE,
    SALT,
    SCALE,
    SEED,
    SETTINGS,
    SPREAD,
    TIMELOCK,
    USDC,
    WAIT,
    WALK,
    YEAR,
    ZERO,
    add_hip3_dex,
    block_usdc,
    claim_cash,
    claim_shares,
    create,
    deposit,
    factory_code,
    give_usdc,
    install_agent,
    leverage,
    logs,
    make_vault,
    pc,
    price,
    pulls,
    redeem_and_wait,
    request_deposit,
    request_redeem,
    settle,
    to_due,
    vault_code,
)
from hyper_vyper.testing import SPOT_DEX

from src import allowlist

STRANGER = boa.env.generate_address("stranger")


@pytest.fixture
def deployed(sim):
    return make_vault(sim)


@pytest.fixture
def vault(deployed):
    return deployed.vault


def orders(sim):
    return [e.args for e in sim.events if e.name == "limit_order"]


def to_cutoff(sim, vault):
    """Move to the first second of the cutoff before the next settle."""
    target = vault.last_settle() + PERIOD - CUTOFF
    sim.advance(seconds=target - boa.env.evm.patch.timestamp)


def gain(sim, vault, pnl):
    sim.add_pnl(vault, unrealized=pnl)
    sim.advance()


# --- Setup -------------------------------------------------------------------------


def test_factory_seeds_the_vault_at_one_dollar(sim, deployed):
    vault = deployed.vault
    assert deployed.factory.is_vault(vault.address)
    assert vault.balanceOf(DEAD) == SEED * SCALE // DOLLAR == vault.totalSupply()
    assert (
        vault.last_value() == SEED == sim.perp(vault).usd
    )  # the first settle pushed it
    assert price(vault) == DOLLAR
    assert sim.account(vault).abstraction == 1  # disabled
    assert sim.account(vault).agents["vault"] == str(AGENT).lower()


def test_a5_a_gift_to_a_new_vault_moves_the_price_by_the_gift(sim, deployed):
    """Mallory gifts $100,000 to a new vault with a $1,000 seed. The seed shares take
    the gift, so the price goes from $1 to $101, and $71 after the 30% fee. Bob's $1
    deposit still buys $1 of shares, less the spread."""
    vault = deployed.vault
    sim.usdc.mint(vault, 100_000 * USDC)
    shares = deposit(sim, vault, BOB, 1 * USDC)
    assert 70 * DOLLAR < price(vault) < 72 * DOLLAR
    assert shares > 0
    assert vault.convertToAssets(shares) >= 1 * USDC * 9_990 // 10_000


def test_a28_factory_refuses_other_code(sim, deployed):
    with boa.reverts("vault code hash mismatch"):
        create(sim, deployed.factory, vault_code=b"\x00" * 10)


def test_story10_anyone_launches_a_vault_for_its_own_owner(sim, deployed):
    """Carol pays the seed and launches a vault that Bob owns, with his own fee and
    limits. Only Bob can change it."""
    settings = [1_000, 100_000 * USDC, 20_000, 100]
    address = create(sim, deployed.factory, CAROL, owner=BOB, settings=settings)
    vault = vault_code.at(address)
    assert deployed.factory.is_vault(address)
    assert [vault.setting(i) for i in range(4)] == settings
    assert vault.balanceOf(DEAD) == vault.totalSupply() > 0
    with boa.env.prank(CAROL), boa.reverts("owner"):
        vault.propose(FEE, 0)
    with boa.env.prank(BOB):
        vault.propose(FEE, 0)


def test_vault_fits_the_contract_size_limit(vault):
    """EIP-170: deployed code, immutables included, is at most 24,576 bytes."""
    assert len(boa.env.evm.get_code(vault.address)) <= 24_576


def test_erc165_and_erc7575(sim, vault):
    for interface_id in (
        0x01FFC9A7,
        0x2F0A18C5,
        0xF815C03D,
        0xE3BC4E65,
        0xCE3BBE50,
        0x620EE8E4,
    ):
        assert vault.supportsInterface(interface_id.to_bytes(4, "big"))
    assert vault.share() == vault.address
    assert vault.vault(sim.usdc.address) == vault.address
    assert vault.vault(ZERO) == ZERO
    assert vault.vault(ALICE) == ZERO


def test_deploy_emits_initial_owner_and_guardian_events(sim, deployed):
    """Indexers can reconstruct the initial owner and guardian from logs alone."""
    address = create(sim, deployed.factory, CAROL, owner=BOB, guardian=ALICE)
    v = vault_code.at(address)
    roles = [
        (e.role, e.account)
        for e in deployed.factory.get_logs()
        if type(e).__name__ == "RoleChanged"
    ]
    guardians = [
        (e.account, e.allowed)
        for e in deployed.factory.get_logs()
        if type(e).__name__ == "GuardianSet"
    ]
    assert ("owner", BOB) in roles
    assert (ALICE, True) in guardians
    assert v.owner() == BOB and v.guardian(ALICE)


def test_erc7540_previews_revert_and_claimable_views_show_the_claim(sim, vault):
    """ERC-7540: previews revert for asynchronous requests. The vault has none, so a
    call reverts. The claimable views show what a claim pays."""
    for name in ("previewDeposit", "previewMint", "previewRedeem", "previewWithdraw"):
        data = keccak(text=f"{name}(uint256)")[:4] + encode(["uint256"], [1])
        with pytest.raises(Revert):
            boa.env.raw_call(vault.address, data=data)
    shares = deposit(sim, vault, ALICE, 1_000 * USDC)
    assert vault.totalAssets() == vault.last_value()
    redeem_and_wait(sim, vault, ALICE, shares)
    settle(sim, vault)
    settle(sim, vault)
    assert vault.claimableRedeemRequest(0, ALICE) == vault.maxRedeem(ALICE) == shares


def test_erc20_allowance_and_receivers(sim, vault):
    shares = deposit(sim, vault, ALICE, 1_000 * USDC)
    with boa.env.prank(ALICE):
        vault.approve(BOB, shares)
    with boa.env.prank(BOB):
        vault.transferFrom(ALICE, BOB, shares // 2)
        with boa.reverts("not allowed"):
            vault.transfer(vault.address, 1)
    assert vault.allowance(ALICE, BOB) == shares - shares // 2


# --- Story 1: deposit through a settle ---------------------------------------------------


def test_deposit_waits_for_the_settle_price_plus_spread(sim, vault):
    assert request_deposit(vault, ALICE, 10_000 * USDC) == 0  # the ERC-7540 request id
    assert vault.pendingDepositRequest(0, ALICE) == 10_000 * USDC
    assert vault.last_value() == SEED  # waiting USDC is not part of the value
    gain(sim, vault, 0)
    settle(sim, vault)
    expected = 10_000 * USDC * SCALE // (DOLLAR * (10_000 + SPREAD) // 10_000)
    assert vault.claimableDepositRequest(0, ALICE) == 10_000 * USDC
    assert vault.maxMint(ALICE) == expected
    assert claim_shares(vault, ALICE) == expected
    assert vault.balanceOf(ALICE) == expected
    assert vault.last_value() == SEED + 10_000 * USDC
    assert sim.perp(vault).usd == SEED + 10_000 * USDC  # settle pushed the cash


@pytest.mark.parametrize("method", ["deposit", "mint"])
@pytest.mark.parametrize("receiver", [ALICE, BOB])
@pytest.mark.parametrize("divisor", [1, 3])
def test_standard_claim_selectors_match_explicit_self(
    sim, vault, method, receiver, divisor
):
    """Story 6: real calldata spends the caller's unclaimed deposit, with the same
    rounding and events. A claim of a deposit does not take USDC a second time."""
    request_deposit(vault, ALICE, 1_000 * USDC)
    settle(sim, vault)
    request = vault.deposit_request(ALICE)
    batch_price = vault.deposit_price(request.batch)
    if method == "deposit":
        assets = vault.maxDeposit(ALICE) // divisor
        shares = assets * SCALE // batch_price
        amount, expected = assets, shares
    else:
        shares = vault.maxMint(ALICE) // divisor
        assets = (shares * batch_price + SCALE - 1) // SCALE
        amount, expected = shares, assets
    cash = [sim.usdc.balanceOf(a) for a in (ALICE, BOB, vault.address)]
    supply, held = vault.totalSupply(), vault.balanceOf(vault.address)
    with boa.env.prank(ALICE):
        sim.usdc.approve(vault.address, 0)  # a claim needs no asset allowance
    outcomes = []
    for explicit in (False, True):
        with boa.env.anchor():
            types, args = ["uint256", "address"], [amount, receiver]
            if explicit:
                types.append("address")
                args.append(ALICE)
            selector = keccak(text=f"{method}({','.join(types)})")[:4]
            result = boa.env.raw_call(
                vault.address, sender=ALICE, data=selector + encode(types, args)
            )
            logs = result.get_log_entries()
            assert int.from_bytes(result.output, "big") == expected
            assert vault.balanceOf(receiver) == shares
            assert vault.balanceOf(vault.address) == held - shares
            assert vault.totalSupply() == supply
            assert vault.deposit_request(ALICE).amount == request.amount - assets
            assert vault.deposit_request(ALICE).batch == request.batch
            assert vault.deposit_request(BOB).amount == 0
            assert [sim.usdc.balanceOf(a) for a in (ALICE, BOB, vault.address)] == cash
            assert len(logs) == 2  # share Transfer, then Deposit
            assert logs[-1][1] == (
                int.from_bytes(
                    keccak(text="Deposit(address,address,uint256,uint256)"), "big"
                ),
                int(str(ALICE), 16),
                int(str(receiver), 16),
            )
            assert logs[-1][2] == encode(["uint256", "uint256"], [assets, shares])
            outcomes.append((result.output, logs))
    assert outcomes[0] == outcomes[1]


@pytest.mark.parametrize("method", ["deposit", "mint"])
def test_operator_must_name_the_controller_in_a_claim(sim, vault, method):
    """Story 6: approval never changes whose deposit a two-argument call spends."""
    request_deposit(vault, ALICE, 1_000 * USDC)
    request_deposit(vault, BOB, 400 * USDC)
    settle(sim, vault)
    fn = getattr(vault, method)
    with boa.env.prank(BOB), boa.reverts("not operator"):
        fn(1, BOB, ALICE)
    with boa.env.prank(ALICE):
        vault.setOperator(BOB, True)
    amount = vault.maxDeposit(BOB) if method == "deposit" else vault.maxMint(BOB)
    bob_shares = vault.maxMint(BOB)
    with boa.env.prank(BOB):
        fn(amount, ALICE)  # receiver differs from the default controller
        assert vault.balanceOf(ALICE) == bob_shares
        assert vault.maxDeposit(BOB) == 0
        assert vault.maxDeposit(ALICE) == 1_000 * USDC
        with boa.reverts():
            fn(1, ALICE)  # approval does not give this call Alice's deposit
        fn(1, BOB, ALICE)
    with boa.env.prank(ALICE):
        vault.setOperator(BOB, False)
    with boa.env.prank(BOB), boa.reverts("not operator"):
        fn(1, BOB, ALICE)


@pytest.mark.parametrize("method", ["deposit", "mint"])
def test_claim_overloads_send_shares_to_any_receiver_but_zero_or_the_vault(sim, method):
    """A12: a standard claim sends shares to a receiver the policy never approved."""
    policy = allowlist.deploy(OWNER)
    policy.add(ALICE, sender=OWNER)
    vault = make_vault(sim, policy.address).vault
    request_deposit(vault, ALICE, 1_000 * USDC)
    settle(sim, vault)
    fn = getattr(vault, method)
    amount = vault.maxDeposit(ALICE) if method == "deposit" else vault.maxMint(ALICE)
    with boa.env.prank(ALICE):
        for receiver in (ZERO, vault.address):
            with boa.reverts("not allowed"):
                fn(amount, receiver)
        assert vault.maxDeposit(ALICE) == 1_000 * USDC
        fn(amount, BOB)
    assert vault.balanceOf(BOB) > 0
    assert vault.maxDeposit(ALICE) == 0


def test_a4_a_request_near_the_settle_joins_the_next_batch(sim, vault):
    """A request made when the settle price is nearly known must not get that price. Here
    Mallory waits until five minutes before the settle, then for the settle. Bob asks
    one second earlier and gets the settle price."""
    target = vault.last_settle() + PERIOD - CUTOFF
    sim.advance(seconds=target - 1 - boa.env.evm.patch.timestamp)
    request_deposit(vault, BOB, 10_000 * USDC)
    assert vault.deposit_request(BOB).batch == vault.deposit_batch()
    to_cutoff(sim, vault)
    request_deposit(vault, ALICE, 10_000 * USDC)
    assert vault.deposit_request(ALICE).batch == vault.deposit_batch() + 1
    settle(sim, vault)
    assert vault.maxDeposit(ALICE) == 0
    assert vault.pendingDepositRequest(0, ALICE) == 10_000 * USDC
    settle(sim, vault)
    assert vault.maxDeposit(ALICE) == 10_000 * USDC


def test_a4_a_request_in_the_settle_transaction_is_not_priced_by_it(sim, vault):
    sim.advance(seconds=PERIOD)
    request_deposit(vault, ALICE, 10_000 * USDC)
    vault.settle()
    assert vault.maxDeposit(ALICE) == 0


def test_a4_a_resume_inside_the_cutoff_reverts(sim, vault):
    """Alice's deposit waits through a stop, and she can cancel it until the owner
    resumes. So the owner cannot resume in the last five minutes before a settle can
    run, or once it can run, when she could choose with the settle price in view. Just
    after a settle the resume works, and she cannot cancel after it."""
    request_deposit(vault, ALICE, 1_000 * USDC)
    with boa.env.prank(GUARDIAN):
        vault.stop(SALT)
    settle(sim, vault)
    assert vault.pendingDepositRequest(0, ALICE) == 1_000 * USDC
    to_cutoff(sim, vault)
    for wait in (CUTOFF, 0):
        with boa.env.prank(OWNER), boa.reverts("cutoff"):
            vault.resume()
        sim.advance(seconds=wait)
    vault.settle()
    with boa.env.prank(OWNER):
        vault.resume()
    with boa.env.prank(ALICE), boa.reverts("deposits open"):
        vault.cancel_deposit(ALICE, ALICE)
    settle(sim, vault)
    assert vault.maxDeposit(ALICE) == 1_000 * USDC


def test_a_new_request_claims_the_last_one_or_waits_for_its_batch(sim, vault):
    """One request per side for each controller. A request takes more only in its own
    batch, and a new request first claims the unclaimed one."""
    request_deposit(vault, ALICE, 1_000 * USDC)
    request_deposit(vault, ALICE, 1_000 * USDC)
    to_cutoff(sim, vault)
    with boa.reverts("wait for your batch"):
        request_deposit(vault, ALICE, 500 * USDC)  # the cutoff puts it a batch later
    settle(sim, vault)
    owed = vault.maxMint(ALICE)
    request_deposit(vault, ALICE, 500 * USDC)
    assert vault.balanceOf(ALICE) == owed > 0
    assert vault.maxDeposit(ALICE) == 0
    assert vault.pendingDepositRequest(0, ALICE) == 500 * USDC


def test_anyone_claims_into_the_controller(sim, vault):
    """Story 6: a stranger claims Alice's shares and USDC, and they land with Alice,
    rounded down as deposit and redeem round. Her own deposit call then fails (A41)."""
    shares = deposit(sim, vault, ALICE, 10_000 * USDC)
    redeem_and_wait(sim, vault, ALICE, shares)
    request_deposit(vault, ALICE, 3_000 * USDC)
    settle(sim, vault)
    settle(sim, vault)
    owed_shares, unclaimed_redemptions = vault.maxMint(ALICE), vault.maxWithdraw(ALICE)
    assert owed_shares > 0 and unclaimed_redemptions > 9_980 * USDC
    before = sim.usdc.balanceOf(ALICE)
    with boa.env.prank(STRANGER):
        vault.claim(ALICE)
    deposit_log, withdraw_log = (
        e for e in vault.get_logs() if type(e).__name__ in ("Deposit", "Withdraw")
    )
    assert vault.balanceOf(ALICE) == owed_shares
    assert sim.usdc.balanceOf(ALICE) == before + unclaimed_redemptions
    assert (deposit_log.owner, deposit_log.shares) == (ALICE, owed_shares)
    assert (withdraw_log.sender, withdraw_log.receiver) == (STRANGER, ALICE)
    assert vault.maxRedeem(ALICE) == vault.maxDeposit(ALICE) == 0
    with boa.env.prank(STRANGER), boa.reverts("nothing to claim"):
        vault.claim(ALICE)
    for fn in (vault.deposit, vault.mint, vault.redeem, vault.withdraw):
        with boa.env.prank(ALICE), boa.reverts("nothing to claim"):
            fn(0, ALICE, ALICE)
        with boa.env.prank(ALICE), boa.reverts("nothing to claim"):
            fn(1, ALICE, ALICE)


def test_only_the_controller_or_its_operator_requests_for_it(sim, vault):
    """Otherwise a stranger could push a settled claim into an integrator's account."""
    for controller in (ALICE, ZERO, vault.address):
        with boa.env.prank(BOB), boa.reverts("not operator"):
            vault.requestDeposit(1_000 * USDC, controller, BOB)
    shares = deposit(sim, vault, BOB, 1_000 * USDC)
    with boa.env.prank(BOB), boa.reverts("not operator"):
        vault.requestRedeem(shares, ALICE, BOB)
    with boa.env.prank(ALICE):
        vault.setOperator(BOB, True)
    with boa.env.prank(BOB):
        vault.requestDeposit(1_000 * USDC, ALICE, BOB)
    assert vault.pendingDepositRequest(0, ALICE) == 1_000 * USDC


def test_requests_and_claims_refuse_nothing(sim, vault):
    with boa.reverts("zero assets"):
        request_deposit(vault, ALICE, 0)
    request_deposit(vault, ALICE, 1_000 * USDC)
    with boa.env.prank(ALICE), boa.reverts("nothing to claim"):
        vault.deposit(1, ALICE, ALICE)  # not priced yet
    settle(sim, vault)
    shares = claim_shares(vault, ALICE)
    with boa.reverts("zero shares"):
        redeem_and_wait(sim, vault, ALICE, 0)
    redeem_and_wait(sim, vault, ALICE, shares)
    with boa.env.prank(ALICE), boa.reverts("nothing to claim"):
        vault.redeem(1, ALICE, ALICE)  # not filled yet
    with boa.env.prank(GUARDIAN):
        vault.stop(SALT)
    with boa.env.prank(BOB), boa.reverts("nothing waiting"):
        vault.cancel_deposit(BOB, BOB)
    for fn in (vault.deposit, vault.mint, vault.redeem, vault.withdraw):
        with boa.env.prank(CAROL), boa.reverts("nothing to claim"):
            fn(0, CAROL, CAROL)


def test_empty_deposit_batch_advances_without_writing_price_or_minting(sim, vault):
    """An empty deposit batch still advances `deposit_batch` so cutoff requests move
    up, while leaving `deposit_price` at 0 and emitting no zero-share mint Transfer."""
    b = vault.deposit_batch()
    sim.advance(seconds=3_400)  # inside CUTOFF of batch `b`
    request_deposit(vault, ALICE, 1_000 * USDC)
    assert vault.deposit_request(ALICE).batch == b + 1
    sim.advance(seconds=200)
    vault.settle()
    assert vault.deposit_batch() == b + 1 and vault.deposit_price(b) == 0
    assert not any(type(e).__name__ == "Transfer" for e in vault.get_logs())
    settle(sim, vault)
    assert vault.deposit_batch() == b + 2 and vault.deposit_price(b + 1) > 0
    assert vault.maxDeposit(ALICE) == 1_000 * USDC


def test_an_operator_requests_and_claims_for_its_controller(sim, vault):
    """Story 6."""
    with boa.env.prank(ALICE):
        vault.setOperator(BOB, True)
    request_deposit(vault, ALICE, 1_000 * USDC)
    settle(sim, vault)
    with boa.env.prank(STRANGER), boa.reverts("not operator"):
        vault.deposit(vault.maxDeposit(ALICE), ALICE, ALICE)
    with boa.env.prank(BOB):
        shares = vault.deposit(vault.maxDeposit(ALICE), ALICE, ALICE)
        assert vault.requestRedeem(shares, ALICE, ALICE) == 0  # needs no allowance
    assert vault.pendingRedeemRequest(0, ALICE) == shares
    sim.advance(seconds=WAIT + PERIOD)
    settle(sim, vault)
    settle(sim, vault)
    before = sim.usdc.balanceOf(ALICE)
    with boa.env.prank(BOB):
        vault.redeem(vault.maxRedeem(ALICE), ALICE, ALICE)
    assert sim.usdc.balanceOf(ALICE) > before + 990 * USDC


def test_deposit_limit_counts_waiting_deposits(sim, vault):
    """A limit on the settled value alone would let a whole limit wait in one batch
    and another arrive before the settle."""
    room = SETTINGS[DEPOSIT_LIMIT] - SEED
    give_usdc(sim, vault, ALICE, room)
    request_deposit(vault, ALICE, room)
    with boa.reverts("deposit limit"):
        request_deposit(vault, BOB, 1)
    settle(sim, vault)
    with boa.reverts("deposit limit"):
        request_deposit(vault, BOB, 1)


def test_stopped_deposits_wait_and_only_waiting_ones_cancel(sim, vault):
    """A stop prices no deposits, so each waiting depositor can take the USDC back.
    Alice's $1,000 was priced before the stop and is hers as shares, so it cannot
    come back as USDC too. Bob takes back $500 and Carol $0.000001. The owner
    resumes, and the next settle prices none of what they took back."""
    give_usdc(sim, vault, CAROL)
    request_deposit(vault, ALICE, 1_000 * USDC)
    settle(sim, vault)
    request_deposit(vault, BOB, 500 * USDC)
    request_deposit(vault, CAROL, 1)
    with boa.env.prank(BOB), boa.reverts("deposits open"):
        vault.cancel_deposit(BOB, BOB)
    with boa.env.prank(GUARDIAN):
        vault.stop(SALT)
    with boa.reverts("deposits stopped"):
        request_deposit(vault, ALICE, 1_000 * USDC)
    settle(sim, vault)
    assert vault.maxDeposit(BOB) == 0 and vault.waiting_deposits() == 500 * USDC + 1
    with boa.env.prank(ALICE), boa.reverts("nothing waiting"):
        vault.cancel_deposit(ALICE, ALICE)
    for user, amount in ((BOB, 500 * USDC), (CAROL, 1)):
        before = sim.usdc.balanceOf(user)
        with boa.env.prank(user):
            vault.cancel_deposit(user, user)
        assert sim.usdc.balanceOf(user) == before + amount
    assert vault.waiting_deposits() == 0
    with boa.env.prank(OWNER):
        vault.resume()
    value = vault.last_value()
    settle(sim, vault)
    [e] = logs(vault, "Settled")
    assert e.deposit_assets == 0 and vault.last_value() == value
    assert vault.maxDeposit(ALICE) == 1_000 * USDC


def test_before_the_first_settle_a_cancel_with_nothing_waiting_reverts(sim, deployed):
    """A guardian stops a new vault before its first settle, so the deposit batch is
    still 0, the same as an empty request's. A stranger with no request still cannot
    cancel, so no cancel logs $0 that nobody deposited."""
    vault = vault_code.at(create(sim, deployed.factory, CAROL))
    with boa.env.prank(GUARDIAN):
        vault.stop(SALT)
    assert vault.deposit_batch() == 0
    with boa.reverts("nothing waiting"):
        vault.cancel_deposit(STRANGER, STRANGER, sender=STRANGER)


# --- Story 3: redemption through a settle -------------------------------------------------------


def test_redemption_is_filled_when_its_cash_is_here(sim, vault):
    """Bob's deposit pays Alice's redemption in the same settle, with no transfer."""
    shares = deposit(sim, vault, ALICE, 10_000 * USDC)
    request_deposit(vault, BOB, 20_000 * USDC)
    redeem_and_wait(sim, vault, ALICE, shares)
    settle(sim, vault)
    paid = shares * vault.redeem_price(vault.redeem_request(ALICE).batch) // SCALE
    assert vault.maxWithdraw(ALICE) == paid
    assert 9_980 * USDC < paid < 10_000 * USDC  # two spreads
    before = sim.usdc.balanceOf(ALICE)
    claim_cash(vault, ALICE)
    assert sim.usdc.balanceOf(ALICE) == before + paid


def test_a_redemption_stays_on_hypercore_until_two_hours_before_it_is_due(sim, vault):
    """Story 3: cash pulled at the request would sit idle for the whole wait, and
    the holders who stay would earn less. Settle pulls it two periods before the due
    hour, and the redemption gets the first price after its wait."""
    shares = deposit(sim, vault, ALICE, 10_000 * USDC)
    sim.advance(seconds=1_000)
    start = boa.env.evm.patch.timestamp
    request_redeem(vault, ALICE, shares)
    to_due(sim, vault, ALICE, hours=3)
    settle(sim, vault)
    assert sim.perp(vault).usd == 11_000 * USDC and sim.usdc.balanceOf(vault) == 0
    due = vault.redeem_request(ALICE).batch * PERIOD
    sim.advance(seconds=due - 2 * PERIOD - 1 - boa.env.evm.patch.timestamp)
    assert vault.plan().need == 0  # one second before the two hours
    settle(sim, vault)  # two hours before
    assert sim.usdc.balanceOf(vault) > 10_000 * USDC
    settle(
        sim, vault
    )  # one hour before: the cash is here, and the redemption is not due
    assert vault.maxRedeem(ALICE) == 0
    settle(sim, vault)
    assert vault.maxRedeem(ALICE) == shares and vault.agent() == AGENT
    assert WAIT <= boa.env.evm.patch.timestamp - start <= WAIT + 2 * PERIOD


def test_a_stuck_redemption_does_not_delay_a_later_one(sim, vault):
    """Alice's $2,000 redemption is stuck behind positions, and Bob's $1,000 comes due
    three hours later. Once the manager frees the cash, one pull serves both, and
    Bob is paid at his due hour."""
    a = deposit(sim, vault, ALICE, 8_000 * USDC) // 4
    b = deposit(sim, vault, BOB, 1_000 * USDC)
    hold_all_cash_in_a_short(sim, vault)
    request_redeem(vault, ALICE, a)
    sim.advance(seconds=3 * PERIOD)
    request_redeem(vault, BOB, b)
    to_due(sim, vault, ALICE, hours=2)
    for _ in range(4):  # two hours before Alice's due hour to one after it
        settle(sim, vault)
    assert vault.maxRedeem(ALICE) == 0
    close_the_short(sim, vault)
    settle(sim, vault)
    settle(sim, vault)  # Bob's due hour
    assert vault.maxRedeem(ALICE) == a and vault.maxRedeem(BOB) == b


def test_a11_a_later_redemption_waits_behind_a_stuck_one(sim, vault):
    """Alice's $2,000 redemption is stuck behind positions. Bob's $1,000 comes due
    three hours later, and a $1,500 gift on HyperEVM would pay him alone. Settle stops
    at the first batch it cannot fill, so Bob waits too, until the manager frees the
    cash for both."""
    a = deposit(sim, vault, ALICE, 8_000 * USDC) // 4
    b = deposit(sim, vault, BOB, 1_000 * USDC)
    hold_all_cash_in_a_short(sim, vault)
    request_redeem(vault, ALICE, a)
    sim.advance(seconds=3 * PERIOD)
    request_redeem(vault, BOB, b)
    give_usdc(sim, vault, CAROL, 1_500 * USDC)
    sim.usdc.transfer(vault, 1_500 * USDC, sender=CAROL)
    to_due(sim, vault, BOB)
    for _ in range(2):
        settle(sim, vault)
    assert vault.maxRedeem(ALICE) == vault.maxRedeem(BOB) == 0
    assert sim.usdc.balanceOf(vault) >= 1_500 * USDC
    close_the_short(sim, vault)
    settle(sim, vault)
    settle(sim, vault)
    assert vault.maxRedeem(ALICE) == a and vault.maxRedeem(BOB) == b


def test_a11_one_pull_pays_a_stuck_redemption_and_one_due_30_hours_later(sim):
    """Alice's $1,000 redemption is stuck behind positions for 40 hours, and Bob's $1,000
    falls due 30 hours after hers, with a settle each hour. The fee stops while either
    is late. Once the manager frees the cash, one pull serves both and the next settle
    pays both."""
    vault = make_vault(sim, settings=[0, *SETTINGS[1:3], 500]).vault
    a = deposit(sim, vault, ALICE, 1_000 * USDC)
    b = deposit(sim, vault, BOB, 1_000 * USDC)
    hold_all_cash_in_a_short(sim, vault)
    request_redeem(vault, ALICE, a)
    sim.advance(seconds=30 * PERIOD)
    request_redeem(vault, BOB, b)
    to_due(sim, vault, BOB)
    for _ in range(10):
        settle(sim, vault)
    close_the_short(sim, vault)
    for _ in range(2):
        settle(sim, vault)
        [e] = logs(vault, "Settled")
        assert e.management_shares == 0
    assert vault.maxRedeem(ALICE) == a and vault.maxRedeem(BOB) == b
    settle(sim, vault)
    [e] = logs(vault, "Settled")
    assert e.management_shares > 0


def test_a11_after_an_outage_one_settle_pays_two_redemptions_60_hours_apart(sim, vault):
    """Alice asks to redeem, and Bob asks 60 hours later. Nobody settles until three
    hours after Bob's due hour, and the cash for both is on HyperEVM. The first settle
    pays both, and it pushes none of Bob's cash away."""
    a = deposit(sim, vault, ALICE, 1_000 * USDC)
    b = deposit(sim, vault, BOB, 1_000 * USDC)
    request_redeem(vault, ALICE, a)
    sim.advance(seconds=60 * PERIOD)
    request_redeem(vault, BOB, b)
    to_due(sim, vault, BOB, hours=-3)
    sim.usdc.mint(vault.address, 10_000 * USDC)
    vault.settle()
    assert vault.maxRedeem(ALICE) == a and vault.maxRedeem(BOB) == b


def test_a_deposit_goes_to_hypercore_while_a_redemption_waits(sim, vault):
    """Settle keeps what the redemptions due soon need and pushes the rest."""
    shares = deposit(sim, vault, ALICE, 10_000 * USDC)
    request_redeem(vault, ALICE, shares // 10)
    to_due(sim, vault, ALICE, hours=2)
    settle(sim, vault)
    before = sim.perp(vault).usd
    request_deposit(vault, BOB, 50_000 * USDC)
    settle(sim, vault)
    assert sim.perp(vault).usd > before + 49_000 * USDC
    assert sim.usdc.balanceOf(vault) > 1_000 * USDC


def hold(sim, vault, portfolio):
    """Give the vault the positions in `portfolio`, {read index: (coins, price)}, opened
    at that price. CoreSim then adds them up in each DEX's margin summary at the
    mark price, with 10x margin."""
    for index, (szi, px) in portfolio.items():
        sim.set_price("mark_px", index, px)
        sim.set_position(vault, index, szi=szi, entry_ntl=abs(szi) * px)
        sim.set_leverage(vault, index, 10)
    sim.publish()


def test_settle_gas_does_not_grow_with_the_positions_held(sim):
    """Settle reads one summary for each listed DEX and no market. A vault with 120
    positions over three DEXes settles for the gas of a vault with one position."""
    vault = hip3_vault(sim, dexes=(1, 2))
    deposit(sim, vault, ALICE, 99_000 * USDC)
    for dex in (1, 2):
        to_dex(sim, vault, dex, 20_000 * USDC)
    gas = []
    for names in (1, 120):
        # $1,000 of each name at $10 a coin, on DEX 0, 1 and 2 in turn, long and short
        hold(
            sim,
            vault,
            {i % 3 * 10_000 + i // 3: (10**7 * (-1) ** i, 100) for i in range(names)},
        )
        settle(sim, vault)
        gas.append(vault._computation.get_gas_used())
    held = sum(sim.perp(vault, dex=d).ntl_pos for d in range(3))
    assert held == 120_000 * USDC and vault.last_value() == 100_000 * USDC
    assert abs(gas[1] - gas[0]) * 100 <= gas[0], gas


# HyperEVM's CoreWriter uses 26,747 gas for a pull. The account mode action is
# shorter than a pull, so the test counts it at the same gas, which is at most too
# high. CoreSim's CoreWriter stores each action and costs about 200,000, so the test
# swaps its gas for the real one. The precompile reads keep CoreSim's gas model.
CORE_WRITER = bytes.fromhex("33" * 20)
CORE_WRITER_GAS = 26_747
INTRINSIC_GAS = 21_000 + 4 * 16  # a transaction, and settle()'s four calldata bytes


@pytest.mark.ignore_isolation  # lock_changes ends the checkpoint that boa reverts to
def test_a6_the_largest_settle_over_8_hip3_dexes_fits_a_small_block(sim):
    """Settle's largest transaction. After an outage one settle takes both fees and
    the protocol's part, prices a deposit batch, fills each hour of one walk, pulls
    for the next walk from spot, DEX 0 and each of 8 HIP-3 DEXes (10 pulls, HyperCore's
    per-block sendAsset limit), and sets the account mode. As a new transaction with
    HyperEVM's CoreWriter it uses 1,112,297 gas, just over a third of a 3M small block.
    The vault refuses a 9th DEX."""
    dexes = list(range(1, 9))
    vault = make_vault(
        sim, dexes=dexes, settings=[5_000, 10**13, 30_000, 500], protocol_fee=1_000
    ).vault
    assert vault.listed_dexes() == dexes
    with boa.env.prank(OWNER), boa.reverts("too many DEXes"):
        vault.propose(ADD_DEX, 9)
    users = [boa.env.generate_address() for _ in range(2 * WALK)]
    for i, user in enumerate(users):  # the first walk is small, so a gift pays it
        give_usdc(sim, vault, user, 2_000 * USDC)
        request_deposit(vault, user, (100 if i < WALK else 2_000) * USDC)
    settle(sim, vault)
    settle(sim, vault)
    request_deposit(vault, ALICE, 1_000 * USDC)
    each = sim.perp(vault).usd // 10  # the same on spot, DEX 0 and each HIP-3 DEX
    sim.set_spot(vault, 0, each * 100)
    for dex in [0, *dexes]:
        sim.set_perp(
            vault, dex=dex, usd=each, ntl_pos=10 * USDC, margin_used=each * 7 // 100
        )
    sim.publish()
    for user in users:
        claim_shares(vault, user)
        sim.advance(seconds=PERIOD)
        request_redeem(vault, user, vault.balanceOf(user))
    sim.advance(seconds=WAIT + PERIOD)
    sim.usdc.mint(vault.address, 1_300 * USDC)  # the cash of the first walk, and a gain
    gas = []
    for _ in range(3):
        sim.advance(seconds=PERIOD)
        # Titanoboa keeps every slot warm between calls. This starts the settle as a
        # new transaction, with cold slots and each slot's first write at full cost.
        boa.env.evm.vm.state.lock_changes()
        vault.settle()
        c = vault._computation
        actions = [ch.get_gas_used() for ch in c.children if ch.msg.to == CORE_WRITER]
        if not gas:
            (e,) = logs(vault, "Settled")
            assert e.fee_shares and e.management_shares and e.deposit_assets
            assert e.redeem_shares and vault.balanceOf(PROTOCOL)
            assert len(actions) == 11  # 10 pulls and the account mode
        sim.advance()
        gas.append(
            c.get_gas_used()
            - sum(actions)
            + len(actions) * CORE_WRITER_GAS
            + INTRINSIC_GAS
        )
    assert {dex for dex, _ in pulls(sim)} == {SPOT_DEX, 0, *dexes}
    assert all(vault.maxRedeem(user) > 0 for user in users)
    assert max(gas) == gas[0] == 1_112_297, gas
    assert gas[0] * 3 // 2 < 3_000_000  # a gas limit of 1.5 times the use still fits


def test_a_quiet_period_before_a_request_adds_no_wait(sim, vault):
    shares = deposit(sim, vault, ALICE, 10_000 * USDC)
    sim.advance(seconds=60 * 86_400)
    settle(sim, vault)
    request_redeem(vault, ALICE, shares)
    sim.advance(seconds=WAIT + PERIOD)
    settle(sim, vault)
    settle(sim, vault)
    assert vault.maxRedeem(ALICE) == shares


def test_the_pull_margin_covers_a_wobble_but_not_a_rise(sim, vault):
    """The pull brings 1% more than Alice's $50,000 redemption needs. A $200 dip an
    hour before the due hour moves no cash. A 2% rise just before the due hour is more
    than the margin covers, so the due settle pulls the rest, and the next one pays."""
    a = deposit(sim, vault, ALICE, 50_000 * USDC)
    deposit(sim, vault, BOB, 50_000 * USDC)
    request_redeem(vault, ALICE, a)
    to_due(sim, vault, ALICE, hours=2)
    settle(sim, vault)  # the pull
    gain(sim, vault, -200 * USDC)
    settle(sim, vault)
    [e] = logs(vault, "Settled")
    assert e.asked == 0
    gain(sim, vault, 2_200 * USDC)
    settle(sim, vault)
    assert vault.maxRedeem(ALICE) == 0
    settle(sim, vault)
    assert vault.maxRedeem(ALICE) == a


def test_redemption_waits_one_settle_for_a_pull(sim, vault):
    shares = deposit(sim, vault, ALICE, 10_000 * USDC)
    redeem_and_wait(sim, vault, ALICE, shares)
    before = sim.usdc.balanceOf(vault)
    settle(sim, vault)
    [e] = logs(vault, "Settled")
    assert vault.maxRedeem(ALICE) == 0
    assert sim.usdc.balanceOf(vault) > 10_000 * USDC  # the pull landed
    assert e.asked < 0 and sim.usdc.balanceOf(vault) - before == -e.asked, (
        "asked is minus the pull"
    )
    settle(sim, vault)
    assert vault.maxRedeem(ALICE) == shares
    assert claim_cash(vault, ALICE) > 9_980 * USDC


def test_a7_a_batch_that_waits_takes_no_new_requests(sim, vault):
    """Otherwise Mallory adds a little more before each settle, and the batch never
    has enough cash."""
    a = deposit(sim, vault, ALICE, 10_000 * USDC)
    b = deposit(sim, vault, BOB, 10_000 * USDC)
    redeem_and_wait(sim, vault, ALICE, a)
    settle(sim, vault)
    assert vault.maxRedeem(ALICE) == 0
    request_redeem(vault, BOB, b)
    assert vault.redeem_request(BOB).batch > vault.redeem_request(ALICE).batch
    settle(sim, vault)
    assert vault.maxRedeem(ALICE) == a and vault.maxRedeem(BOB) == 0


def test_a7_a_second_redemption_waits_for_the_first(sim, vault):
    """One redemption per controller, and nobody can move it or add to it. Otherwise a top-up
    would leave a due hour short, or put the redemption off when the price is nearly known.
    The settle is late here, and ten minutes after the due hour the request still
    reverts. After the fill, a request claims the first redemption and starts a new one."""
    shares = deposit(sim, vault, ALICE, 10_000 * USDC)
    request_redeem(vault, ALICE, shares // 2)
    request = vault.redeem_request(ALICE)
    for wait in (2 * DAY, WAIT - 2 * DAY + 600):
        sim.advance(seconds=wait)
        with boa.reverts("wait for your batch"):
            request_redeem(vault, ALICE, 1)
    assert vault.redeem_request(ALICE) == request
    settle(sim, vault)
    settle(sim, vault)
    owed, before = vault.maxWithdraw(ALICE), sim.usdc.balanceOf(ALICE)
    request_redeem(vault, ALICE, shares // 4)
    assert sim.usdc.balanceOf(ALICE) == before + owed > 4_990 * USDC
    assert vault.redeem_request(ALICE).amount == shares // 4


def test_a_redemption_claims_the_owners_priced_deposit_first(sim, vault):
    """Bob's deposit is priced and nobody claimed it, so his shares are still in
    the vault. His redemption request claims them into his own address and then takes
    them. With another controller, the owner's deposit still goes to the owner."""
    request_deposit(vault, ALICE, 1_000 * USDC)
    request_deposit(vault, BOB, 1_000 * USDC)
    settle(sim, vault)
    owed = vault.maxMint(BOB)
    assert vault.balanceOf(BOB) == 0 and owed == vault.maxMint(ALICE) > 0
    request_redeem(vault, BOB, owed)
    assert vault.redeem_request(BOB).amount == owed and vault.maxMint(BOB) == 0
    with boa.env.prank(ALICE):
        vault.setOperator(STRANGER, True)
    with boa.env.prank(STRANGER):
        vault.requestRedeem(owed // 2, STRANGER, ALICE)  # her shares, his request
    assert vault.balanceOf(ALICE) == owed - owed // 2 and vault.maxMint(ALICE) == 0
    assert vault.redeem_request(STRANGER).amount == owed // 2
    assert vault.balanceOf(STRANGER) == 0


def test_every_redemption_in_a_batch_gets_one_price(sim, vault):
    a = deposit(sim, vault, ALICE, 10_000 * USDC)
    b = deposit(sim, vault, BOB, 30_000 * USDC)
    request_redeem(vault, ALICE, a)
    redeem_and_wait(sim, vault, BOB, b)
    settle(sim, vault)
    settle(sim, vault)
    batch = vault.redeem_request(ALICE).batch
    assert vault.redeem_request(BOB).batch == batch
    assert claim_cash(vault, ALICE) == a * vault.redeem_price(batch) // SCALE
    assert claim_cash(vault, BOB) == b * vault.redeem_price(batch) // SCALE


def test_withdraw_dust_is_claimed_by_the_next_redemption(sim, vault):
    """withdraw(maxWithdraw) rounds the shares up and can leave shares worth less
    than one unit of USDC. The next redemption claims them for $0 instead of reverting."""
    shares = deposit(sim, vault, ALICE, 10_000 * USDC)
    redeem_and_wait(sim, vault, ALICE, shares)
    settle(sim, vault)
    settle(sim, vault)
    with boa.env.prank(ALICE):
        vault.withdraw(vault.maxWithdraw(ALICE), ALICE, ALICE)
    assert vault.maxWithdraw(ALICE) == 0 and vault.maxRedeem(ALICE) > 0
    more = deposit(sim, vault, ALICE, 1_000 * USDC)
    before = sim.usdc.balanceOf(ALICE)
    redeem_and_wait(sim, vault, ALICE, more)
    assert sim.usdc.balanceOf(ALICE) == before
    assert (
        vault.redeem_request(ALICE).amount
        == more
        == vault.pendingRedeemRequest(0, ALICE)
    )


def test_every_conversion_rounds_for_the_vault_and_by_no_more_than_it_must(sim):
    """The first batch is priced at exactly $1.0005, so 1,000 shares cost exactly
    $1,000.50 and mint takes not a unit more. A $1,999.50 gift then makes each of
    the 2,000 shares worth exactly $2, and the redemption price is $1.999, so withdrawing
    $1.999 spends exactly 1 share. The fee is 0, so the gift adds no fee shares."""
    vault = make_vault(sim, settings=[0, *SETTINGS[1:]]).vault
    assert vault.decimals() == 18
    request_deposit(vault, ALICE, 1_000_500_000)
    settle(sim, vault)
    assert vault.pendingDepositRequest(0, ALICE) == 0
    assert vault.claimableDepositRequest(0, ALICE) == 1_000_500_000
    assert vault.maxMint(ALICE) == 1_000 * DOLLAR
    with boa.env.prank(ALICE):
        assert vault.mint(1_000 * DOLLAR, ALICE) == 1_000_500_000
    sim.usdc.mint(vault, 1_999_500_000)
    settle(sim, vault)
    assert price(vault) == 2 * DOLLAR
    assert vault.convertToShares(2 * USDC) == DOLLAR
    redeem_and_wait(sim, vault, ALICE, 1_000 * DOLLAR)
    settle(sim, vault)
    settle(sim, vault)
    assert (
        vault.redeem_price(vault.redeem_request(ALICE).batch) == 1_999 * DOLLAR // 1_000
    )
    with boa.env.prank(ALICE):
        assert vault.withdraw(1_999_000, ALICE, ALICE) == DOLLAR


def test_mint_and_withdraw_round_up_when_one_unit_is_left_over(sim, vault):
    """A loss leaves the $1,000 vault worth $0.000001, and Bob's $1,000 then buys almost
    10**12 shares. A loss to $0.002 prices Carol's deposit at 2,001 and Bob's
    redemption at 1,999, in USDC units per 10**12 shares. Both prices are prime to 10,
    so Carol can mint a number of shares whose cost leaves exactly 1 over a whole unit,
    and Bob can withdraw an amount whose shares leave exactly 1 over a whole share.
    Each still pays one unit more."""
    sim.set_perp(vault, usd=1)
    sim.publish()
    settle(sim, vault)
    bob = deposit(sim, vault, BOB, 1_000 * USDC)
    give_usdc(sim, vault, CAROL)
    request_deposit(vault, CAROL, 1 * USDC)
    redeem_and_wait(sim, vault, BOB, bob)
    sim.set_perp(vault, usd=2_000)
    sim.publish()
    settle(sim, vault)
    d_price = vault.deposit_price(vault.deposit_request(CAROL).batch)
    r_price = vault.redeem_price(vault.redeem_request(BOB).batch)
    assert (d_price, r_price) == (2_001, 1_999)
    shares = pow(
        d_price, -1, SCALE
    )  # shares * d_price leaves 1 over a multiple of SCALE
    with boa.env.prank(CAROL):
        assert vault.mint(shares, CAROL) == shares * d_price // SCALE + 1
    assets = pow(
        SCALE, -1, r_price
    )  # assets * SCALE leaves 1 over a multiple of r_price
    with boa.env.prank(BOB):
        assert vault.withdraw(assets, BOB, BOB) == assets * SCALE // r_price + 1


def test_low_price_stops_deposits_at_the_spread_floor(sim, vault):
    """At price 1,999, BPS // SPREAD is 2,000, so the 5 bps deposit spread rounds
    down to 0. Settle stops deposits with 'low price' so waiting depositors can
    cancel, while redemptions still fill at r_price == 1,998. Below price 2, r_price
    is 0 and settle also skips cash moves."""
    sim.set_perp(vault, usd=1)
    sim.publish()
    settle(sim, vault)
    assert vault.last_value() == 1
    assert vault.convertToShares(1) == vault.totalSupply()
    # Price 1,999: just below BPS // SPREAD (2,000).
    bob = deposit(sim, vault, BOB, 1_000 * USDC)
    give_usdc(sim, vault, CAROL)
    carol_before = sim.usdc.balanceOf(CAROL)
    request_deposit(vault, CAROL, 1 * USDC)
    redeem_and_wait(sim, vault, BOB, bob // 4)
    sim.set_perp(vault, usd=0)
    sim.usdc.mint(vault, 1_999)
    sim.publish()
    settle(sim, vault)
    [stopped] = logs(vault, "Stopped")
    assert (stopped.agent_cleared, stopped.reason) == (False, "low price")
    assert vault.deposits_stopped() and vault.maxDeposit(CAROL) == 0
    assert vault.redeem_price(vault.redeem_request(BOB).batch) == 1_998
    assert vault.maxRedeem(BOB) == bob // 4
    claim_cash(vault, BOB)
    with boa.env.prank(CAROL):
        vault.cancel_deposit(CAROL, CAROL)
    assert sim.usdc.balanceOf(CAROL) == carol_before
    # Drop further so post-fee price is 1 (r_price == 0): deposits stop and cash moves skip.
    with boa.env.prank(OWNER):
        vault.resume()
    sim.set_perp(vault, usd=1)
    with boa.env.prank(vault.address):
        sim.usdc.transfer(DEAD, sim.usdc.balanceOf(vault))
    sim.publish()
    request_deposit(vault, CAROL, 1)
    settle(sim, vault)
    [settled2] = logs(vault, "Settled")
    [stopped2] = logs(vault, "Stopped")
    assert settled2.price == 1 and settled2.asked == 0
    assert (stopped2.agent_cleared, stopped2.reason) == (False, "low price")
    assert vault.maxDeposit(CAROL) == 0
    with boa.env.prank(CAROL):
        vault.cancel_deposit(CAROL, CAROL)


def test_zero_redeem_price_skips_cash_moves_and_keeps_evm_cash(sim, vault):
    """When perp PnL is deeply negative and value clamps to 0 (r_price == 0), settle
    skips _move_cash so surviving HyperEVM cash is not pushed into an underwater perp
    account."""
    deposit(sim, vault, ALICE, 9_000 * USDC)
    sim.usdc.mint(vault, 1_000 * USDC)
    sim.add_pnl(vault, unrealized=-20_000 * USDC)
    sim.advance()
    settle(sim, vault)
    [settled] = logs(vault, "Settled")
    assert settled.value == 0 and settled.price == 0 and settled.asked == 0
    assert sim.usdc.balanceOf(vault) == 1_000 * USDC


def test_management_fee_caps_elapsed_at_one_year(sim):
    """Even after 25 years without a settle at a 5% annual management fee, the fee
    caps elapsed time at one year instead of underflowing value - fee."""
    vault = make_vault(sim, settings=[0, 10**13, 30_000, 500]).vault
    supply_before = vault.totalSupply()
    sim.advance(seconds=25 * 365 * 86_400)
    vault.settle()
    [e] = logs(vault, "Settled")
    expected_fee = SEED * 500 // 10_000
    expected_shares = expected_fee * supply_before // (SEED - expected_fee)
    assert e.management_shares == expected_shares
    assert vault.totalSupply() == supply_before + expected_shares


def test_plan_and_settle_work_before_hypercore_activation(sim, deployed):
    """Before the vault is activated on HyperCore, plan() returns no pulls instead of
    reverting on precompiles, and settle() runs cleanly."""
    vault = vault_code.at(create(sim, deployed.factory))
    p = vault.plan()
    assert p.need == 0 and p.short == 0 and p.pulls == []
    settle(sim, vault)
    assert vault.last_value() == SEED


def test_erc7540_requests_log_id_0_and_one_unit_requests_are_claimed(sim, vault):
    """ERC-7540: the vault adds up every request, so each request logs requestId 0.
    A keeper claims a request of one unit: a deposit of 1 wei of USDC, then a redemption
    of 1 share wei alone in its hour, which pays 0 USDC."""
    deposit(sim, vault, ALICE, 1_000 * USDC)
    request_deposit(vault, ALICE, 1)
    assert logs(vault, "DepositRequest")[0].requestId == 0
    settle(sim, vault)
    assert vault.maxDeposit(ALICE) == 1
    vault.claim(ALICE, sender=STRANGER)
    assert vault.maxDeposit(ALICE) == 0
    request_redeem(vault, ALICE, 1)
    assert logs(vault, "RedeemRequest")[0].requestId == 0
    sim.advance(seconds=WAIT + PERIOD)
    settle(sim, vault)
    assert vault.maxRedeem(ALICE) == 1 and vault.waiting_redemptions() == 0
    vault.claim(ALICE, sender=STRANGER)
    assert vault.maxRedeem(ALICE) == 0
    request_redeem(vault, ALICE, 1)
    sim.advance(seconds=WAIT + PERIOD)
    settle(sim, vault)
    with boa.env.prank(ALICE):
        assert vault.redeem(1, ALICE, ALICE) == 0
    assert vault.maxRedeem(ALICE) == 0


def test_a8_a_blocked_receiver_blocks_only_its_own_claim(sim, vault):
    """Circle blocks Alice. Bob's claim in the same batch still pays, and Alice can
    claim to another address."""
    a = deposit(sim, vault, ALICE, 10_000 * USDC)
    b = deposit(sim, vault, BOB, 10_000 * USDC)
    request_redeem(vault, ALICE, a)
    redeem_and_wait(sim, vault, BOB, b)
    settle(sim, vault)
    settle(sim, vault)
    block_usdc(sim, ALICE)
    with boa.env.prank(ALICE), boa.reverts("Blacklistable: account is blacklisted"):
        vault.redeem(a, ALICE, ALICE)
    assert claim_cash(vault, BOB) > 9_980 * USDC
    with boa.env.prank(ALICE):
        paid = vault.redeem(a, STRANGER, ALICE)
    assert sim.usdc.balanceOf(STRANGER) == paid > 9_980 * USDC


def test_a8_a_blocked_controller_fails_only_its_own_claim(sim, vault):
    """A keeper claims for each controller. Alice's call fails, Bob's pays, and
    Alice's next redemption waits until she claims to another address."""
    a = deposit(sim, vault, ALICE, 10_000 * USDC)
    b = deposit(sim, vault, BOB, 10_000 * USDC)
    request_redeem(vault, ALICE, a // 2)
    redeem_and_wait(sim, vault, BOB, b)
    settle(sim, vault)
    settle(sim, vault)
    block_usdc(sim, ALICE)
    with boa.env.prank(STRANGER):
        with boa.reverts("Blacklistable: account is blacklisted"):
            vault.claim(ALICE)
        vault.claim(BOB)
    assert vault.maxRedeem(BOB) == 0 and vault.maxRedeem(ALICE) == a // 2
    with boa.reverts("Blacklistable: account is blacklisted"):
        redeem_and_wait(sim, vault, ALICE, a // 2)
    with boa.env.prank(ALICE):
        vault.redeem(a // 2, STRANGER, ALICE)
    redeem_and_wait(sim, vault, ALICE, a // 2)


def test_a36_a_refused_pull_moves_nothing(sim, vault):
    shares = deposit(sim, vault, ALICE, 10_000 * USDC)
    request_redeem(vault, ALICE, shares)
    to_due(sim, vault, ALICE, hours=2)
    sim.fail_next("send_asset")
    settle(sim, vault)
    assert sim.usdc.balanceOf(vault) == 0
    assert sim.perp(vault).usd == 11_000 * USDC
    settle(sim, vault)  # pulls again, an hour before the redemption is due
    settle(sim, vault)
    assert vault.maxRedeem(ALICE) == shares and vault.agent() == AGENT


def test_a36_ticks_against_each_pull_still_pay_a_manager_who_freed_enough(sim, vault):
    """The manager frees just what the redemption needs, and the price ticks $2 against
    every pull before it lands. A pull that takes all the free margin leaves 0.5%,
    so each one lands and the redemption is paid."""
    shares = deposit(sim, vault, ALICE, 10_000 * USDC)
    request_redeem(vault, ALICE, shares // 2)
    need = (shares // 2) * price(vault) // SCALE * 9_995 // 10_000 * 10_100 // 10_000
    account = sim.perp(vault).usd
    sim.set_perp(vault, margin_used=account - need - 1 * USDC)
    sim.publish()
    to_due(sim, vault, ALICE, hours=2)
    for _ in range(6):
        if vault.maxRedeem(ALICE):
            break
        vault.settle()
        sim.add_pnl(vault, unrealized=-2 * USDC)
        sim.advance()
        sim.advance(seconds=3_600)
    assert sim.failures == []  # HyperCore refused no pull
    assert vault.maxRedeem(ALICE) == shares // 2 and vault.agent() == AGENT


def test_a_large_redemption_never_levers_the_holders_who_stay_past_the_limit(sim):
    """HyperCore asks for 5% margin, so it would send Alice's 80% from free margin
    and leave the rest at 10x. The pulls stop at 3x, and the redemption waits until the
    manager sells her share of the positions. The vault holds $10,000, with
    $20,000 of positions at 2x on a 3x limit, and Alice owns $8,000 of it."""
    vault = make_vault(sim, settings=[0, 5_000_000 * USDC, 30_000, 0]).vault
    a = deposit(sim, vault, ALICE, 8_000 * USDC)
    deposit(sim, vault, BOB, 1_000 * USDC)
    sim.set_position(vault, BTC, szi=10_000)  # $10,000
    sim.set_position(vault, ETH, szi=250_000)  # 2.5 ETH = $10,000
    sim.set_perp(vault, ntl_pos=20_000 * USDC, margin_used=1_000 * USDC)
    sim.publish()
    request_redeem(vault, ALICE, a)
    to_due(sim, vault, ALICE, hours=2)
    for _ in range(4):
        settle(sim, vault)
        assert leverage(sim, vault) <= 3
    assert vault.maxRedeem(ALICE) == 0
    sim.set_perp(vault, ntl_pos=4_000 * USDC, margin_used=200 * USDC)  # the sale
    sim.publish()
    settle(sim, vault)
    settle(sim, vault)
    assert vault.maxRedeem(ALICE) == a and leverage(sim, vault) <= 3


# --- Story 9: the fee ------------------------------------------------------------------


def test_fee_is_taken_at_settle_against_the_high_water_mark(sim, vault):
    deposit(sim, vault, ALICE, 9_000 * USDC)
    gain(sim, vault, 1_000 * USDC)  # $10,000 to $11,000
    supply, high_water = (
        vault.totalSupply(),
        vault.high_water_mark(),
    )  # the deposit's spread raised it
    settle(sim, vault)
    gross = 11_000 * USDC * SCALE // supply
    fee = (gross - high_water) * supply // SCALE * SETTINGS[FEE] // 10_000
    fee_shares = vault.balanceOf(MANAGER)
    assert fee_shares == fee * supply // (11_000 * USDC - fee)
    assert vault.high_water_mark() == 11_000 * USDC * SCALE // (supply + fee_shares)
    settle(sim, vault)  # no new high, no new fee
    assert vault.balanceOf(MANAGER) == fee_shares


def test_the_protocol_takes_its_part_and_holders_pay_the_same_fee(sim):
    """Two vaults gain $1,000 on $10,000. With a 10% protocol fee, the protocol gets
    a tenth of the fee shares and the manager the rest. The supply and the price
    after the fee are the same as with no protocol fee, so holders pay the same."""
    plain, cut = (make_vault(sim, protocol_fee=f).vault for f in (0, 1_000))
    for v in (plain, cut):
        settle(
            sim, v
        )  # each vault's clock starts fresh, so the deposit misses no cutoff
        deposit(sim, v, ALICE, 9_000 * USDC)
        gain(sim, v, 1_000 * USDC)
        settle(sim, v)
    total = plain.balanceOf(MANAGER)
    assert total > 0 and plain.balanceOf(PROTOCOL) == 0
    assert cut.balanceOf(PROTOCOL) == total * 1_000 // 10_000
    assert cut.balanceOf(MANAGER) == total - cut.balanceOf(PROTOCOL)
    assert cut.totalSupply() == plain.totalSupply() and price(cut) == price(plain)
    assert (cut.protocol_fee(), cut.protocol_recipient()) == (1_000, PROTOCOL)


def test_no_protocol_fee_mints_nothing_to_the_protocol(sim):
    vault = make_vault(sim).vault
    settle(sim, vault)
    deposit(sim, vault, ALICE, 9_000 * USDC)
    gain(sim, vault, 1_000 * USDC)
    settle(sim, vault)
    receivers = [e.receiver for e in logs(vault, "Transfer")]
    assert MANAGER in receivers and PROTOCOL not in receivers


def test_a_factory_cannot_give_the_protocol_more_than_20_percent(sim):
    make_vault(sim, protocol_fee=2_000)
    with boa.reverts("protocol fee"):
        make_vault(sim, protocol_fee=2_001)


def test_a_factory_with_no_protocol_fee_needs_no_protocol_recipient(sim):
    """A factory with no protocol fee may name no recipient. With any fee, the
    recipient must be able to hold the fee shares."""
    code = vault_code.compiler_data.bytecode
    create(sim, factory_code.deploy(keccak(code), 0, ZERO))
    with boa.reverts("not allowed"):
        create(sim, factory_code.deploy(keccak(code), 1, ZERO))


def test_fee_shares_go_to_any_recipient_the_policy_never_approved(sim):
    """The fees are paid in shares, and shares move freely, so the fee and protocol
    recipients need no place on an allowlist."""
    policy = allowlist.deploy(OWNER)
    make_vault(sim, policy.address, protocol_fee=1_000)


def test_a3_the_holders_keep_the_whole_spread(sim, vault):
    """A deposit and a redemption each pay the spread to the holders. The high-water mark rises with
    it, so no later settle takes a fee from it."""
    shares = deposit(sim, vault, ALICE, 10_000 * USDC)
    redeem_and_wait(sim, vault, ALICE, shares // 2)
    while vault.redeem_batch() <= vault.redeem_request(ALICE).batch:
        settle(sim, vault)
    assert price(vault) > DOLLAR and vault.balanceOf(MANAGER) == 0
    before = price(vault)
    settle(sim, vault)
    assert vault.balanceOf(MANAGER) == 0 and price(vault) == before


def test_deposits_and_redemptions_in_the_fee_settle_pay_no_fee_for_each_other(
    sim, vault
):
    """Settle takes the fee before it prices the batches, so a new depositor never
    pays for a gain before they joined, and the fee does not grow with the deposit."""
    shares = deposit(sim, vault, ALICE, 9_000 * USDC)
    gain(sim, vault, 1_000 * USDC)
    supply, high_water = vault.totalSupply(), vault.high_water_mark()
    request_deposit(vault, BOB, 100_000 * USDC)
    redeem_and_wait(sim, vault, ALICE, shares)
    settle(sim, vault)
    gross = 11_000 * USDC * SCALE // supply
    fee = (gross - high_water) * supply // SCALE * SETTINGS[FEE] // 10_000
    assert vault.balanceOf(MANAGER) == fee * supply // (11_000 * USDC - fee)
    after_fee = 11_000 * USDC * SCALE // (supply + vault.balanceOf(MANAGER))
    assert (
        vault.deposit_price(vault.deposit_request(BOB).batch)
        == after_fee * 10_005 // 10_000
    )
    assert (
        vault.redeem_price(vault.redeem_request(ALICE).batch)
        == after_fee * 9_995 // 10_000
    )


def test_a22_a_wash_redemption_below_the_mark_never_shrinks_the_recovery(sim):
    """Below the high-water mark, a batch spread scales the high-water mark by the same
    ratio as the price (rounded up). Depositing and redeeming through a nearly empty
    vault never shrinks the percentage gain needed before fees resume."""
    vault = make_vault(sim, seed=10 * USDC, settings=[2_000, 10**13, 30_000, 0]).vault
    # Crash a vault holding only the $10 seed down 50% to $0.50 a share (needs +100%).
    sim.set_perp(vault, usd=5 * USDC)
    sim.publish()
    settle(sim, vault)
    assert price(vault) == DOLLAR // 2 and vault.high_water_mark() == DOLLAR

    # Deposit and redeem $1,000,000 so ~$500 of exit spread lands on DEAD's 10 seed shares.
    give_usdc(sim, vault, ALICE, 1_000_000 * USDC)
    shares = deposit(sim, vault, ALICE, 1_000_000 * USDC)
    redeem_and_wait(sim, vault, ALICE, shares)
    due = vault.redeem_request(ALICE).batch
    for _ in range(4):
        if vault.redeem_batch() > due:
            break
        settle(sim, vault)
    assert vault.redeem_batch() > due

    # Price jumped ~101x to ~$50.50, and the high-water mark scaled to ~$101.00 (still +100%).
    after_price = price(vault)
    after_hwm = vault.high_water_mark()
    assert after_price > 50 * DOLLAR
    assert after_hwm == 2 * after_price

    # A new depositor joins below the mark: verify non-zero remainder ceiling rounding.
    before_hwm = vault.high_water_mark()
    # Push price to a non-divisor of the mark so (hwm * after) % price != 0.
    sim.set_perp(vault, usd=vault.last_value() * 3 // 5)
    sim.publish()
    give_usdc(sim, vault, CAROL, 100_000 * USDC)
    request_deposit(vault, CAROL, 100_000 * USDC)
    settle(sim, vault)
    (e,) = logs(vault, "Settled")
    after_dep = price(vault)
    assert (before_hwm * after_dep) % e.price != 0
    assert vault.high_water_mark() == -(-before_hwm * after_dep // e.price)
    assert vault.balanceOf(MANAGER) == 0

    # A +50% gain stays below the scaled mark (0 fee); a later gain past it resumes fees.
    gain(sim, vault, vault.last_value() // 2)
    settle(sim, vault)
    assert vault.balanceOf(MANAGER) == 0
    gain(sim, vault, vault.last_value() * 3)
    settle(sim, vault)
    assert vault.balanceOf(MANAGER) > 0


def test_high_water_mark_spread_scaling_caps_instead_of_overflowing(sim):
    """When high_water_mark * after would overflow uint256, settle saturates the mark
    at max_value(uint256) instead of reverting, and exact boundary + remainder-1 cases
    round up cleanly."""
    uint256_max = (1 << 256) - 1
    vault = make_vault(sim, seed=10 * USDC, settings=[2_000, 10**18, 30_000, 0]).vault

    # Four cycles of wiping value down to 1 micro-USDC and cycling $100B through
    # DEAD's 10 seed shares push the intermediate product hwm * after past uint256 max.
    wash = 100_000_000_000 * USDC
    for _ in range(4):
        cash = sim.usdc.balanceOf(vault) - vault.unclaimed_redemptions()
        sim.set_perp(vault, usd=1 - cash)
        sim.publish()
        settle(sim, vault)
        assert not vault.deposits_stopped() and price(vault) >= 2_000

        give_usdc(sim, vault, ALICE, wash)
        shares = deposit(sim, vault, ALICE, wash)
        redeem_and_wait(sim, vault, ALICE, shares)
        due = vault.redeem_request(ALICE).batch
        for _ in range(4):
            if vault.redeem_batch() > due:
                break
            settle(sim, vault)
        assert vault.redeem_batch() > due
        claim_cash(vault, ALICE)

    assert vault.high_water_mark() == uint256_max
    # Another settle with spread stays at max_value(uint256), never reverts, and takes no fee.
    give_usdc(sim, vault, BOB, 1_000_000 * USDC)
    deposit(sim, vault, BOB, 1_000_000 * USDC)
    assert vault.high_water_mark() == uint256_max and vault.balanceOf(MANAGER) == 0

    # Exact overflow boundary (B vs B + 1) and remainder-1 ceiling check.
    def probe(start_hwm=None):
        v = make_vault(sim, settings=[2_000, 10**13, 30_000, 0]).vault
        if start_hwm is not None:
            v.eval(f"self.high_water_mark = {start_hwm}")
        give_usdc(sim, v, ALICE, 1_000 * USDC + 63)
        request_deposit(v, ALICE, 1_000 * USDC + 63)
        settle(sim, v)
        (e0,) = logs(v, "Settled")
        return v, e0.price, price(v)

    _, p0, a0 = probe()
    assert a0 > p0
    bound = uint256_max // a0
    v_at, _, _ = probe(bound)
    assert v_at.high_water_mark() == -(-bound * a0 // p0) < uint256_max
    v_over, _, _ = probe(bound + 1)
    assert v_over.high_water_mark() == uint256_max
    # Remainder-1 check: (hwm * a0) % p0 == 1 kills both floor and off-by-one ceiling bugs.
    rem1_hwm = p0 + pow(a0, -1, p0)
    assert (rem1_hwm * a0) % p0 == 1
    v_rem1, _, _ = probe(rem1_hwm)
    assert v_rem1.high_water_mark() == (rem1_hwm * a0 // p0) + 1


def test_a21_the_fee_can_only_be_decreased(sim):
    """An increase would reach back to every gain, or every second, since the last
    settle. This holds for both fees."""
    vault = make_vault(sim, settings=[*SETTINGS[:3], 200]).vault
    for id in (FEE, MANAGEMENT_FEE):
        fee = vault.setting(id)
        with boa.env.prank(OWNER):
            with boa.reverts("fee never increases"):
                vault.propose(id, fee + 1)
            vault.propose(id, fee - 100)
            assert vault.setting(id) == fee - 100 and vault.pending(id).eta == 0
            with boa.reverts("fee never increases"):
                vault.propose(id, fee)


def management_fee(value, rate, seconds):
    """The USDC the management fee charges, as settle computes it."""
    return value * rate * seconds // (10_000 * YEAR)


def test_a45_a_depositor_pays_the_management_fee_only_from_the_fill(sim):
    """Bob's $1,000,000 waits in the batch for the hour. Settle charges 2% a year for
    that hour on the $10,000 in the vault, and nothing on Bob's deposit."""
    vault = make_vault(sim, settings=[0, *SETTINGS[1:3], 200]).vault
    deposit(sim, vault, ALICE, 9_000 * USDC)
    request_deposit(vault, BOB, 1_000_000 * USDC)
    value, supply, start = vault.last_value(), vault.totalSupply(), vault.last_settle()
    settle(sim, vault)
    [e] = logs(vault, "Settled")
    fee = management_fee(value, 200, vault.last_settle() - start)
    assert e.management_shares == fee * supply // (value - fee) > 0
    shares = claim_shares(vault, BOB)
    assert vault.convertToAssets(shares) >= 1_000_000 * USDC * 9_995 // 10_000


def test_a46_the_management_fee_counts_seconds_not_settles(sim):
    """Two $1,000,000 vaults at 5% a year, with a flat value. One settles every hour
    for a day, and the other once at the end of the day. Each takes about $136.99."""
    hourly, daily = (
        make_vault(sim, settings=[0, *SETTINGS[1:3], 500]).vault for _ in range(2)
    )
    for v in (hourly, daily):
        settle(
            sim, v
        )  # each vault's clock starts fresh, so the deposit misses no cutoff
        deposit(sim, v, ALICE, 999_000 * USDC)
    start = hourly.last_settle()
    taken = 0
    for _ in range(24):
        settle(sim, hourly)
        [e] = logs(hourly, "Settled")
        taken += e.management_shares * e.price // SCALE
    day = hourly.last_settle() - start  # a few seconds over a day
    sim.advance(seconds=daily.last_settle() + day - boa.env.evm.patch.timestamp)
    daily.settle()
    [e] = logs(daily, "Settled")
    expected = management_fee(1_000_000 * USDC, 500, day)
    assert e.management_shares * e.price // SCALE == pytest.approx(expected, rel=1e-6)
    assert taken == pytest.approx(expected, rel=1e-6)


def test_a46_a_late_settle_after_a_gain_charges_the_old_value(sim):
    """A $1,000,000 vault at 5% a year doubles in the last second of a day with no
    settle. The settle takes about $136.99, a day on $1,000,000, and not $273.97."""
    vault = make_vault(sim, settings=[0, *SETTINGS[1:3], 500]).vault
    settle(sim, vault)
    deposit(sim, vault, ALICE, 999_000 * USDC)
    sim.advance(seconds=DAY)
    sim.usdc.mint(vault.address, 1_000_000 * USDC)
    start = vault.last_settle()
    vault.settle()
    [e] = logs(vault, "Settled")
    expected = management_fee(1_000_000 * USDC, 500, vault.last_settle() - start)
    assert e.management_shares * e.price // SCALE == pytest.approx(expected, rel=1e-6)


def test_a47_no_management_fee_while_a_redemption_is_late(sim):
    """Alice's $2,000 redemption is stuck behind a short at a 5% fee. The fee runs to one
    hour after her due hour, the time an on-time settle needs to pay her, and then stops
    until she is paid. The settle after that takes only its own hour."""
    vault = make_vault(sim, settings=[0, *SETTINGS[1:3], 500]).vault
    a = deposit(sim, vault, ALICE, 8_000 * USDC) // 4
    hold_all_cash_in_a_short(sim, vault)
    request_redeem(vault, ALICE, a)
    to_due(sim, vault, ALICE, hours=2)

    def taken():
        settle(sim, vault)
        [e] = logs(vault, "Settled")
        return e.management_shares

    assert all(
        taken() > 0 for _ in range(4)
    )  # two hours before her due hour, to one after
    assert taken() == 0 and vault.maxRedeem(ALICE) == 0
    close_the_short(sim, vault)
    assert taken() == 0  # the pull
    assert taken() == 0 and vault.maxRedeem(ALICE) == a  # paid
    start, value = vault.last_settle(), vault.last_value()
    settle(sim, vault)
    [e] = logs(vault, "Settled")
    hour = management_fee(value, 500, vault.last_settle() - start)
    assert e.management_shares * e.price // SCALE == pytest.approx(hour, rel=1e-3)


def test_a47_a_pause_in_settles_takes_no_fee_past_the_late_hour(sim):
    """The last settle is an hour before Alice's stuck redemption falls due, and then
    nobody settles for three days. The next settle takes the fee for two hours only."""
    vault = make_vault(sim, settings=[0, *SETTINGS[1:3], 500]).vault
    a = deposit(sim, vault, ALICE, 8_000 * USDC) // 4
    hold_all_cash_in_a_short(sim, vault)
    request_redeem(vault, ALICE, a)
    to_due(sim, vault, ALICE, hours=1)
    vault.settle()
    due = vault.redeem_request(ALICE).batch * PERIOD
    start, value = vault.last_settle(), vault.last_value()
    sim.advance(seconds=3 * DAY)
    vault.settle()
    [e] = logs(vault, "Settled")
    assert vault.maxRedeem(ALICE) == 0
    owed = management_fee(value, 500, due + PERIOD - start)
    assert e.management_shares * e.price // SCALE == pytest.approx(owed, rel=1e-3)


def test_a47_a_pause_after_an_earlier_fill_takes_no_fee_past_the_late_hour(sim):
    """Bob's $100 redemption is paid three hours before Alice's stuck $2,000 falls due.
    The last settle is one hour and one second before her due hour, and then nobody
    settles for three days. `redeem_batch` rests on her hour, not on an empty hour
    before it, so the next settle takes the fee for about two hours only."""
    vault = make_vault(sim, settings=[0, *SETTINGS[1:3], 500]).vault
    a = deposit(sim, vault, ALICE, 8_000 * USDC) // 4
    b = deposit(sim, vault, BOB, 100 * USDC)
    hold_all_cash_in_a_short(sim, vault)
    sim.set_perp(vault, margin_used=10_100 * USDC)
    sim.publish()
    request_redeem(vault, BOB, b)
    sim.advance(seconds=3 * PERIOD)
    request_redeem(vault, ALICE, a)
    to_due(sim, vault, BOB)
    sim.usdc.mint(vault.address, 101 * USDC)  # the cash for Bob only
    vault.settle()
    sim.advance()
    assert vault.maxRedeem(BOB) == b
    assert vault.redeem_batch() == vault.redeem_request(ALICE).batch
    to_due(sim, vault, ALICE, hours=1)
    sim.advance(seconds=-1)
    vault.settle()
    due = vault.redeem_request(ALICE).batch * PERIOD
    start, value = vault.last_settle(), vault.last_value()
    sim.advance(seconds=3 * DAY)
    vault.settle()
    [e] = logs(vault, "Settled")
    assert vault.maxRedeem(ALICE) == 0
    owed = management_fee(value, 500, due + PERIOD - start)
    assert e.management_shares * e.price // SCALE == pytest.approx(owed, rel=1e-3)


def test_a48_a_dust_redemption_gets_its_pull_like_any_other(sim):
    """A $0.01 redemption comes due with its cash on DEX 0. Settle pulls the few
    cents, the next settle pays it on time, and the management fee never stops."""
    vault = make_vault(sim, settings=[0, *SETTINGS[1:3], 500]).vault
    dust = deposit(sim, vault, ALICE, 8_000 * USDC) // 800_000
    request_redeem(vault, ALICE, dust)
    to_due(sim, vault, ALICE, hours=2)
    settle(sim, vault)
    [e] = logs(vault, "Settled")
    assert -2 * USDC // 100 < e.asked < 0
    while vault.maxRedeem(ALICE) == 0:
        settle(sim, vault)
        [e] = logs(vault, "Settled")
        assert e.management_shares > 0
    assert vault.maxRedeem(ALICE) == dust
    assert vault.last_settle() < (vault.redeem_request(ALICE).batch + 1) * PERIOD


def test_a48_a_redemption_under_a_hundredth_of_a_cent_is_paid_on_time_after_a_rise(
    sim,
):
    """Alice redeems 99 micro-dollars. The pull margin rounds up, so the pull brings
    100. The price rises 0.5% in the last hour, and the due settle still pays her."""
    vault = make_vault(sim, settings=[0, *SETTINGS[1:]]).vault  # no performance fee
    deposit(sim, vault, ALICE, 9_000 * USDC)
    r_price = price(vault) * (10_000 - SPREAD) // 10_000
    request_redeem(vault, ALICE, 996 * SCALE // (10 * r_price))
    due = vault.redeem_request(ALICE).batch
    to_due(sim, vault, ALICE, hours=2)
    settle(sim, vault)
    settle(sim, vault)
    gain(sim, vault, vault.last_value() // 200)
    settle(sim, vault)
    assert vault.maxRedeem(ALICE) > 0
    assert due * PERIOD <= vault.last_settle() < (due + 1) * PERIOD


def test_the_performance_fee_starts_above_the_mark_after_the_management_fee(sim):
    """The high-water mark is $1.00, the fees are 2% a year and 20%, and the vault gains 2% in a
    year. The management fee takes about the whole gain, so the performance fee takes
    nothing and the high-water mark stays. A later gain pays the performance fee only above the
    high-water mark, on the supply after the management fee."""
    vault = make_vault(sim, settings=[2_000, *SETTINGS[1:3], 200]).vault
    high_water = vault.high_water_mark()
    gain(sim, vault, 20 * USDC)  # $1,000 to $1,020
    sim.advance(seconds=YEAR)
    vault.settle()
    [e] = logs(vault, "Settled")
    assert e.management_shares > 0 and e.fee_shares == 0
    assert e.price < high_water and vault.high_water_mark() == high_water
    assert vault.last_value() == 1_020 * USDC
    gain(sim, vault, 100 * USDC)
    supply, value = vault.totalSupply(), vault.last_value() + 100 * USDC
    settle(sim, vault)
    [e] = logs(vault, "Settled")
    supply += e.management_shares
    fee = (value * SCALE // supply - high_water) * supply // SCALE * 2_000 // 10_000
    assert e.fee_shares == fee * supply // (value - fee) > 0
    assert (
        vault.high_water_mark() == e.price == value * SCALE // (supply + e.fee_shares)
    )


def test_the_protocol_takes_its_part_of_the_management_fee(sim):
    """Both fees mint in one settle, and the protocol gets a tenth of each."""
    vault = make_vault(sim, settings=[*SETTINGS[:3], 500], protocol_fee=1_000).vault
    deposit(sim, vault, ALICE, 9_000 * USDC)
    paid = vault.balanceOf(MANAGER), vault.balanceOf(PROTOCOL)
    gain(sim, vault, 1_000 * USDC)
    settle(sim, vault)
    [e] = logs(vault, "Settled")
    assert e.management_shares > 0 and e.fee_shares > 0
    to_protocol = vault.balanceOf(PROTOCOL) - paid[1]
    assert to_protocol == e.management_shares // 10 + e.fee_shares // 10
    assert vault.balanceOf(MANAGER) - paid[0] + to_protocol == (
        e.management_shares + e.fee_shares
    )


# --- The value -------------------------------------------------------------------------


def test_a9_a_gift_raises_the_value_for_every_holder(sim, vault):
    """Mallory gifts $1,000 and deposits $1,000 in the same settle. Settle prices her
    deposit after the gift, so her shares are worth less than she paid."""
    deposit(sim, vault, ALICE, 9_000 * USDC)
    sim.usdc.mint(vault, 1_000 * USDC)
    request_deposit(vault, BOB, 1_000 * USDC)
    settle(sim, vault)
    assert vault.last_value() == 12_000 * USDC  # the fee is paid in shares
    assert vault.balanceOf(MANAGER) > 0
    assert vault.convertToAssets(claim_shares(vault, BOB)) < 1_000 * USDC


@pytest.mark.parametrize("loss, paid", [(80, True), (82, False)])
def test_the_smallest_seed_pays_the_last_redemption_up_to_an_80_percent_loss(
    sim, loss, paid
):
    """Alice is the only depositor in a vault with the $10 seed. Spot and DEX 0 each
    keep $2, which the seed shares own. After an 80% loss the pulls still pay her whole
    redemption, and after an 82% loss it waits."""
    vault = make_vault(sim, seed=10 * USDC).vault
    shares = deposit(sim, vault, ALICE, 1_000 * USDC)
    settle(sim, vault)
    sim.add_pnl(vault, realized=-1_010 * USDC * loss // 100)
    sim.publish()
    request_redeem(vault, ALICE, shares)
    to_due(sim, vault, ALICE, hours=3)
    for _ in range(6):
        settle(sim, vault)
    assert (vault.maxRedeem(ALICE) == shares) == paid


def test_a_spot_gift_holds_the_last_redemption_until_someone_adds_a_few_dollars(sim):
    """A vault with the $10 seed loses 70%, and Alice, the only depositor, redeems.
    Mallory gifts $3 to HyperCore spot. Spot and DEX 0 each keep $2, so the pulls
    stay $3.85 short of what her redemption needs, and it waits. A gift on HyperEVM would raise
    her redemption by the same amount, but Bob's $10 deposit adds cash at the same price
    and frees it. Mallory gains nothing."""
    vault = make_vault(sim, seed=10 * USDC).vault
    shares = deposit(sim, vault, ALICE, 1_000 * USDC)
    settle(sim, vault)
    sim.add_pnl(vault, realized=-707 * USDC)
    sim.set_spot(vault, 0, sim.spot(vault)[0] + 3 * USDC * 100)
    sim.publish()
    request_redeem(vault, ALICE, shares)
    to_due(sim, vault, ALICE, hours=3)
    for _ in range(14):
        settle(sim, vault)
    assert vault.maxRedeem(ALICE) == 0 and vault.plan().short > 0
    give_usdc(sim, vault, BOB)
    request_deposit(vault, BOB, 10 * USDC)
    settle(sim, vault)
    assert vault.maxRedeem(ALICE) == shares


def test_a_vault_worth_nothing_stops_deposits_and_lets_them_cancel(sim, vault):
    """A negative perp account stops at 0. Nobody buys into an empty vault, each
    waiting depositor can leave, and trading goes on."""
    shares = deposit(sim, vault, ALICE, 9_000 * USDC)
    redeem_and_wait(sim, vault, ALICE, shares)
    request_deposit(vault, BOB, 1_000 * USDC)
    sim.add_pnl(vault, unrealized=-20_000 * USDC)
    sim.advance()
    settle(sim, vault)
    [stopped] = logs(vault, "Stopped")
    assert (stopped.agent_cleared, stopped.reason) == (False, "low price")
    assert vault.last_value() == 0
    assert vault.maxDeposit(BOB) == 0 and vault.maxRedeem(ALICE) == 0
    assert vault.deposits_stopped() and vault.agent() == AGENT
    with boa.reverts("deposits stopped"):
        request_deposit(vault, BOB, 1 * USDC)
    before = sim.usdc.balanceOf(BOB)
    with boa.env.prank(BOB):
        vault.cancel_deposit(BOB, BOB)
    assert sim.usdc.balanceOf(BOB) == before + 1_000 * USDC


def test_settled_shows_the_value_and_each_part_of_it(sim, vault):
    """Story 2: one event per settle carries the value, its parts, the fee, both
    batches and the cash that moved."""
    shares = deposit(sim, vault, ALICE, 9_000 * USDC)
    request_deposit(vault, BOB, 20_000 * USDC)
    redeem_and_wait(sim, vault, ALICE, shares)
    gain(sim, vault, 1_000 * USDC)
    settle(sim, vault)
    [e] = logs(vault, "Settled")
    assert (e.core_spot, e.perp_value) == (0, 11_000 * USDC)
    assert e.fee_shares == vault.balanceOf(MANAGER) > 0
    assert (
        e.price < vault.high_water_mark() == price(vault)
    )  # the batches' spread raised both
    assert (e.deposit_batch, e.deposit_assets) == (
        vault.deposit_request(BOB).batch,
        20_000 * USDC,
    )
    batch = vault.redeem_request(ALICE).batch
    assert e.redeem_batch > batch and e.redeem_shares == shares
    paid = shares * vault.redeem_price(batch) // SCALE
    assert e.value == 31_000 * USDC - paid == vault.last_value()
    assert e.asked == 20_000 * USDC - paid  # Bob's cash pays Alice, the rest is pushed


@pytest.mark.parametrize("refuser", ["wallet", "usdc"])
def test_a35_a_push_that_circle_refuses_leaves_the_cash_to_pay_redemptions(
    sim, vault, refuser
):
    """Circle can pause its CoreDepositWallet, block the vault, or pause USDC so that
    the approve reverts. Settle still runs and prices the deposit. The cash stays on
    HyperEVM with no approval left behind, and it pays redemptions."""
    deposit(sim, vault, ALICE, 10_000 * USDC)
    request_deposit(vault, BOB, 5_000 * USDC)
    if refuser == "wallet":
        boa.env.set_code(sim.wallet.address, b"\x60\x00\x80\xfd")  # PUSH1 0 DUP1 REVERT
    else:
        block_usdc(sim)
    settle(sim, vault)
    assert (
        sim.usdc.balanceOf(vault) == 5_000 * USDC
        and sim.perp(vault).usd == 11_000 * USDC
    )
    assert sim.usdc.allowance(vault, sim.wallet) == 0
    [e] = logs(vault, "Settled")
    assert e.asked == 0
    shares = claim_shares(vault, BOB)
    redeem_and_wait(sim, vault, BOB, shares)
    settle(sim, vault)
    assert claim_cash(vault, BOB) > 4_990 * USDC


@pytest.mark.parametrize("reason", ["paused", "blacklisted"])
def test_a35_a_paused_usdc_skips_pulls(sim, vault, reason):
    """While USDC is paused or blocks the vault, transfer(self, 0) reverts. Settle
    skips pulls instead of debiting HyperCore for a HyperEVM credit that would
    revert, so the HyperCore balance and the vault's value stay whole."""
    shares = deposit(sim, vault, ALICE, 10_000 * USDC)
    request_redeem(vault, ALICE, shares)
    to_due(sim, vault, ALICE, hours=2)
    before = sim.perp(vault).usd
    if reason == "paused":
        block_usdc(sim, paused=True)
    else:
        block_usdc(sim, vault.address)
    settle(sim, vault)
    [e] = logs(vault, "Settled")
    assert e.asked == 0 and pulls(sim, None) == []
    assert sim.perp(vault).usd == before and vault.last_value() == before


def test_zero_post_fee_price_stops_deposits(sim):
    """When pre-fee price is 1 wei (value > 0) and fee share minting drops post-fee
    price to 0, settle still stops deposits so waiting depositors can cancel."""
    vault = make_vault(sim, settings=[0, 10**13, 30_000, 500]).vault
    # Mint ~10**33 raw shares at dust price so a later loss reaches pre-fee price == 1.
    sim.set_perp(vault, usd=1)
    sim.publish()
    settle(sim, vault)  # price == 10**9
    give_usdc(sim, vault, ALICE, 1_000_000 * USDC)
    deposit(sim, vault, ALICE, 1_000_000 * USDC)  # ~10**33 raw shares
    # Set value so pre-fee price is 1 wei, and 1 year of 5% management fee mints shares
    # that push post-fee price down to 0 while value stays nonzero.
    supply = vault.totalSupply()
    val = supply // SCALE + 1
    assert val * SCALE // supply == 1
    sim.set_perp(vault, usd=val)
    sim.publish()
    give_usdc(sim, vault, CAROL, 100 * USDC)
    request_deposit(vault, CAROL, 100 * USDC)
    sim.advance(seconds=365 * 86_400)
    vault.settle()
    [settled] = logs(vault, "Settled")
    assert settled.management_shares > 0 and settled.price == 0
    assert vault.deposits_stopped()
    with boa.env.prank(CAROL):
        vault.cancel_deposit(CAROL, CAROL)
    assert sim.usdc.balanceOf(CAROL) == 100 * USDC


def test_settle_runs_once_an_hour(sim, vault):
    settle(sim, vault)
    with boa.reverts("too early"):
        vault.settle()


# --- Stories 12 and 13: the accounting checks ------------------------------------------------------


def test_a40_a_limit_cut_sells_nothing(sim, vault):
    """A thief with the owner Safe cuts the pull cap to 1x immediately, while
    the vault holds 2x. The next settle sells nothing, and the key stays."""
    deposit(sim, vault, ALICE, 9_000 * USDC)
    sim.set_perp(vault, ntl_pos=20_000 * USDC)  # 2x of $10,000
    sim.publish()
    with boa.env.prank(OWNER):
        vault.propose(PULL_LEVERAGE, 10_000)
    assert vault.setting(PULL_LEVERAGE) == 10_000
    settle(sim, vault)
    assert orders(sim) == []
    assert vault.agent() == AGENT and not vault.deposits_stopped()


def test_a18_a_position_on_an_unlisted_dex_stops_deposits_and_never_the_key(sim, vault):
    """The key moves $13 to DEX 1, which the vault does not list, and opens $11 of
    positions there. The value does not count that DEX, so anyone stops deposits.
    The key keeps trading, and the vault sells nothing."""
    with boa.reverts("listed DEX"):
        vault.check_dex(0)
    with boa.reverts("no position"):
        vault.check_dex(1)
    sim.set_perp(vault, dex=1, usd=13 * USDC, ntl_pos=11 * USDC)
    sim.publish()
    with boa.env.prank(STRANGER):
        vault.check_dex(1)
    (e,) = logs(vault, "Stopped")
    assert (e.reason, e.agent_cleared) == ("dex", False)
    assert vault.agent() == AGENT and vault.deposits_stopped()
    with boa.reverts("deposits stopped"):
        request_deposit(vault, ALICE, 100 * USDC)
    with boa.reverts("already stopped"):
        vault.check_dex(1)
    sim.advance()
    assert orders(sim) == []


def test_a18_a_second_key_that_hides_money_on_the_same_dex_stops_deposits_again(
    sim, vault
):
    """A thief opens $50,000 of positions on unlisted DEX 2 in a $1,000,000 vault, and
    anyone stops deposits. The owner installs a second key and reopens
    deposits. The second key moves $600,000 in all to DEX 2 and holds $3,000,000 of
    positions there. The check keeps no record of the first position, so it fires
    again. The settle prices the vault at $400,000, and no deposit buys at it."""
    deposit(sim, vault, ALICE, 999_000 * USDC)
    to_dex(sim, vault, 2, 10_000 * USDC)
    sim.set_perp(vault, dex=2, ntl_pos=50_000 * USDC, margin_used=5_000 * USDC)
    sim.publish()
    vault.check_dex(2, sender=STRANGER)
    with boa.env.prank(GUARDIAN):
        vault.stop(SALT)
    key2 = boa.env.generate_address("second key")
    install_agent(vault, key2)
    with boa.env.prank(OWNER):
        vault.resume()

    to_dex(sim, vault, 2, 590_000 * USDC)
    sim.set_perp(vault, dex=2, ntl_pos=3_000_000 * USDC, margin_used=600_000 * USDC)
    sim.publish()
    vault.check_dex(2, sender=STRANGER)
    assert vault.agent() == key2 and vault.deposits_stopped()
    with boa.reverts("deposits stopped"):
        request_deposit(vault, BOB, 100_000 * USDC)
    settle(sim, vault)
    assert vault.last_value() == 400_000 * USDC and vault.agent() == key2


def test_a18_a_resume_while_money_is_hidden_is_stopped_again(sim, vault):
    """The owner reopens deposits while a position on an unlisted DEX is still open.
    Anyone stops them again, each time, and the check never touches the key."""
    sim.set_perp(vault, dex=1, usd=13 * USDC, ntl_pos=11 * USDC)
    sim.publish()
    for _ in range(2):  # the check fires again after a resume
        vault.check_dex(1, sender=STRANGER)
        with boa.reverts("already stopped"):
            vault.check_dex(1, sender=STRANGER)
        assert vault.agent() == AGENT and vault.deposits_stopped()
        with boa.env.prank(OWNER):
            vault.resume()
    sim.set_perp(vault, dex=1, ntl_pos=0)  # the key closes the position
    sim.publish()
    with boa.reverts("no position"):
        vault.check_dex(1)


def test_a26_what_an_old_key_left_never_stops_the_new_key(sim, vault):
    """A guardian stops a thief who left a position on unlisted DEX 1. Nobody runs
    the check before the new key is in. The check then stops deposits only, so the
    new key closes the position."""
    sim.set_perp(vault, dex=1, usd=13 * USDC, ntl_pos=11 * USDC)
    sim.publish()
    with boa.env.prank(GUARDIAN):
        vault.stop(SALT)
    new_agent = boa.env.generate_address("new agent")
    install_agent(vault, new_agent)
    with boa.env.prank(OWNER):
        vault.resume()
    vault.check_dex(1, sender=STRANGER)
    assert vault.agent() == new_agent and vault.deposits_stopped()
    sim.set_perp(vault, dex=1, ntl_pos=0)  # the new key closes the position
    sim.publish()
    with boa.reverts("no position"):
        vault.check_dex(1)


def test_a18_money_hidden_while_a_redemption_fills_pays_the_stayers_and_the_fee(sim):
    """Alice and Bob each hold half of a $1,000,000 vault with a 20% performance fee,
    and Alice redeems. The key hides $600,000 on unlisted DEX 2. Anyone stops
    deposits, and the key keeps trading. Alice's half fills at $0.40 a share, so she
    gets $199,900 for shares worth $500,000. The key then brings the $600,000 back.
    The half that stayed is worth $740,130, and the manager holds $59,970 of fee
    shares. Alice lost $300,100, and nothing in the vault pays her back."""
    vault = make_vault(sim, settings=[2_000, *SETTINGS[1:]]).vault
    request_deposit(vault, ALICE, 500_000 * USDC)
    request_deposit(vault, BOB, 499_000 * USDC)  # with the $1,000 seed, the other half
    settle(sim, vault)
    alice, bob = claim_shares(vault, ALICE), claim_shares(vault, BOB)
    assert round(alice * price(vault) / SCALE / USDC) == 500_000  # her half
    redeem_and_wait(sim, vault, ALICE, alice)
    to_dex(sim, vault, 2, 600_000 * USDC)
    sim.set_perp(vault, dex=2, ntl_pos=3_000_000 * USDC, margin_used=600_000 * USDC)
    sim.publish()
    vault.check_dex(2, sender=STRANGER)
    settle(sim, vault)  # pulls her cash
    settle(sim, vault)  # fills her at the low price
    assert vault.agent() == AGENT and vault.last_value() == 400_000 * USDC - (
        paid := claim_cash(vault, ALICE)
    )

    sim.set_perp(vault, dex=2, ntl_pos=0, margin_used=0)  # the key closes the position
    to_dex(sim, vault, 2, -600_000 * USDC)  # and moves the money home
    settle(sim, vault)
    (e,) = logs(vault, "Settled")
    fee = vault.balanceOf(MANAGER) * e.price // SCALE
    stay = (bob + vault.balanceOf(DEAD)) * e.price // SCALE
    # To the dollar: the numbers on the safety page.
    assert [round(x / USDC) for x in (paid, stay, fee)] == [199_900, 740_130, 59_970]
    assert vault.last_value() == 1_000_000 * USDC - paid


def test_a26_a_hold_above_total_does_not_block_settle(sim, vault):
    """If HyperCore ever reads a spot `hold` above `total`, spot counts as no free
    cash. `plan()` and settle still run, so Alice's redemption is paid."""
    shares = deposit(sim, vault, ALICE, 1_000 * USDC)
    redeem_and_wait(sim, vault, ALICE, shares)
    sim.set_spot(vault, 0, 1 * USDC * 100, hold=3 * USDC * 100)
    sim.publish()
    vault.plan()
    settle(sim, vault)
    settle(sim, vault)
    assert vault.maxRedeem(ALICE) == shares


def test_a33_a_gift_on_another_dex_never_stops_the_vault(sim, vault):
    """A USDC gift on an unlisted DEX opens no position, so no check fires on it. The
    value leaves it out until the key moves it home."""
    sim.set_perp(vault, dex=1, usd=500 * USDC)
    sim.set_spot(vault, 0, 500 * USDC * 100)
    sim.publish()
    with boa.reverts("no position"):
        vault.check_dex(1)
    settle(sim, vault)
    assert vault.agent() == AGENT and not vault.deposits_stopped()


def test_a18_a_position_of_one_unit_on_an_unlisted_dex_stops_deposits(sim, vault):
    """A position of $0.000001 on an unlisted DEX is still a position that the value
    cannot see, so anyone stops deposits."""
    sim.set_perp(vault, dex=1, ntl_pos=1)
    sim.publish()
    vault.check_dex(1, sender=STRANGER)
    assert vault.deposits_stopped()


# --- Story 14 and attack A19: redemptions wait for the manager --------------------------------


def hold_all_cash_in_a_short(sim, vault):
    """The manager of story 14: $10,000 of margin behind a short of 0.015 BTC, so no
    pull can pay a redemption."""
    sim.set_position(vault, BTC, szi=-1_500)
    sim.set_perp(vault, ntl_pos=1_500 * USDC, margin_used=10_000 * USDC)
    sim.publish()


def close_the_short(sim, vault):
    """The manager sells the short of `hold_all_cash_in_a_short`, which frees the cash."""
    sim.set_position(vault, BTC, szi=0)
    sim.set_perp(vault, ntl_pos=0, margin_used=0)
    sim.publish()


def test_a19_an_overdue_redemption_waits_and_stops_no_key(sim, vault):
    """Story 14: the manager keeps all cash in margin, so Alice's redemption is late. A day
    of settles pulls nothing, sells nothing and keeps the key. Once the manager frees
    the cash, the next settle pulls it and the one after pays her."""
    shares = deposit(sim, vault, ALICE, 9_000 * USDC)
    hold_all_cash_in_a_short(sim, vault)
    redeem_and_wait(sim, vault, ALICE, shares)
    for _ in range(24):
        settle(sim, vault)
    assert vault.maxRedeem(ALICE) == 0
    assert vault.agent() == AGENT and orders(sim) == []
    close_the_short(sim, vault)
    settle(sim, vault)
    settle(sim, vault)
    assert vault.maxRedeem(ALICE) == shares


def test_a19_a_new_key_goes_in_while_a_redemption_is_overdue(sim, vault):
    """The manager disappears with all cash in margin, and a guardian stops the key.
    The owner installs a new key immediately, and the new manager frees the cash."""
    new_agent = boa.env.generate_address("new agent")
    shares = deposit(sim, vault, ALICE, 9_000 * USDC)
    hold_all_cash_in_a_short(sim, vault)
    redeem_and_wait(sim, vault, ALICE, shares)
    settle(sim, vault)
    with boa.env.prank(GUARDIAN):
        vault.stop(SALT)
    settle(sim, vault)
    assert vault.maxRedeem(ALICE) == 0
    install_agent(vault, new_agent)
    assert vault.agent() == new_agent
    close_the_short(sim, vault)
    settle(sim, vault)
    settle(sim, vault)
    assert vault.maxRedeem(ALICE) == shares


def test_a23_a_redemption_on_the_proposal_day_is_paid_before_the_change(sim, vault):
    """The owner proposes 10x leverage, and Alice asks for 20% of the vault in the
    same hour. She is paid at her due hour, and the change cannot start for almost
    another week."""
    shares = deposit(sim, vault, ALICE, 9_000 * USDC) * 2 // 9
    with boa.env.prank(OWNER):
        vault.propose(PULL_LEVERAGE, 100_000)
    request_redeem(vault, ALICE, shares)
    to_due(sim, vault, ALICE, hours=2)
    for _ in range(3):
        settle(sim, vault)
    assert vault.maxRedeem(ALICE) == shares
    assert boa.env.evm.patch.timestamp < vault.pending(PULL_LEVERAGE).eta - 6 * DAY
    with boa.reverts("not ready"):
        vault.execute(PULL_LEVERAGE)


def test_a23_a_raise_starts_after_the_timelock_while_a_redemption_is_late(sim, vault):
    """The owner proposes a 5x pull cap and a new DEX, and Alice asks to redeem 20%
    of the vault the same day. The manager keeps all the cash in margin, so she is
    still unpaid when the timelock ends. Both changes start anyway: Alice trusts the
    manager to free the cash, as for the trading risk. The management fee still stops
    while she waits."""
    deposit(sim, vault, BOB, 7_000 * USDC)
    shares = deposit(sim, vault, ALICE, 2_000 * USDC)
    hold_all_cash_in_a_short(sim, vault)
    with boa.env.prank(OWNER):
        vault.propose(PULL_LEVERAGE, 50_000)
        vault.propose(ADD_DEX, 1)
    request_redeem(vault, ALICE, shares)
    sim.advance(seconds=TIMELOCK)
    vault.execute(PULL_LEVERAGE)
    vault.execute(ADD_DEX)
    assert vault.setting(PULL_LEVERAGE) == 50_000 and vault.listed_dexes() == [1]
    assert vault.maxRedeem(ALICE) == 0


def test_a35_a_dex_that_never_existed_cannot_be_listed(sim, deployed):
    """Settle reads every listed DEX, and a DEX is never dropped. HyperCore reverts
    the read of a DEX index that never existed, so the vault reads a DEX before it
    lists it."""
    read = sim._READERS[pc.ACCOUNT_MARGIN_SUMMARY]
    sim._READERS = {  # DEX 9 never existed
        **sim._READERS,
        pc.ACCOUNT_MARGIN_SUMMARY: lambda sim, view, data: (
            None if int.from_bytes(data[:32]) == 9 else read(sim, view, data)
        ),
    }
    with boa.env.prank(OWNER), boa.reverts():
        deployed.vault.propose(ADD_DEX, 9)
    with boa.reverts():
        create(sim, deployed.factory, dexes=[1, 9])
    create(sim, deployed.factory, dexes=[1])


# --- Stories 5, 11 and 15: settings, timelock and guardians -------------------------------

#   id: (a value that starts immediately, a value that waits the timelock)
MATRIX = {
    FEE: (2_000, None),
    DEPOSIT_LIMIT: (6_000_000 * USDC, None),
    PULL_LEVERAGE: (20_000, 40_000),
    MANAGEMENT_FEE: (0, None),
    ADD_DEX: (None, 1),
}


@pytest.mark.parametrize("id", sorted(MATRIX))
def test_setting_matrix(vault, id):
    """Each change either starts immediately or waits the timelock. Keeping a setting
    starts immediately, like lowering it."""
    instant, waits = MATRIX[id]
    with boa.env.prank(OWNER):
        if id < ADD_DEX:
            vault.propose(id, vault.setting(id))
            assert vault.pending(id).eta == 0
        if instant is not None:
            vault.propose(id, instant)
            assert vault.pending(id).eta == 0
        if waits is not None:
            vault.propose(id, waits)
            assert vault.pending(id).eta == boa.env.evm.patch.timestamp + TIMELOCK
    with boa.env.prank(ALICE), boa.reverts("owner"):
        vault.propose(id, 1)


def test_a43_a_dex_is_listed_after_the_timelock_and_never_dropped(sim, vault):
    """The owner proposes HIP-3 DEX 1. Until the timelock ends, the value leaves out
    the $500 that sits there. After it, anyone lists the DEX, the value counts the
    $500, and no call drops the DEX or moves its USDC away."""
    deposit(sim, vault, ALICE, 9_000 * USDC)
    to_dex(sim, vault, 1, 500 * USDC)
    with boa.env.prank(OWNER):
        with boa.reverts("listed DEX"):
            vault.propose(ADD_DEX, 0)
        vault.propose(ADD_DEX, 1)
    assert vault.pending(ADD_DEX).eta == boa.env.evm.patch.timestamp + TIMELOCK
    sim.advance(seconds=TIMELOCK - 1)
    with boa.reverts("not ready"):
        vault.execute(ADD_DEX)
    settle(sim, vault)
    assert vault.listed_dexes() == [] and vault.last_value() == 9_500 * USDC
    with boa.env.prank(STRANGER):
        vault.execute(ADD_DEX)
    assert vault.listed_dexes() == [1]
    settle(sim, vault)
    assert vault.last_value() == 10_000 * USDC
    with boa.reverts("listed DEX"):
        vault.check_dex(1)
    with boa.env.prank(OWNER), boa.reverts("listed DEX"):
        vault.propose(ADD_DEX, 1)


def test_hard_limits_are_checked_when_proposed(vault):
    for id, value, reason in (
        (FEE, 5_001, "fee above 50%"),
        (MANAGEMENT_FEE, 501, "fee above 5%"),
        (PULL_LEVERAGE, 100_001, "leverage 1x to 10x"),
        (PULL_LEVERAGE, 9_999, "leverage 1x to 10x"),
        (ADD_DEX, 0, "listed DEX"),
        (7, 1, "unknown setting"),
    ):
        with boa.env.prank(OWNER), boa.reverts(reason):
            vault.propose(id, value)


def test_a23_a_change_starts_after_the_timelock_and_only_once(sim, vault):
    with boa.env.prank(OWNER):
        vault.propose(PULL_LEVERAGE, 40_000)
    sim.advance(seconds=TIMELOCK - 1)
    with boa.reverts("not ready"):
        vault.execute(PULL_LEVERAGE)
    sim.advance(seconds=1)
    with boa.env.prank(STRANGER):
        vault.execute(PULL_LEVERAGE)
    assert (
        vault.setting(PULL_LEVERAGE) == 40_000 and vault.pending(PULL_LEVERAGE).eta == 0
    )
    with boa.reverts("not ready"):
        vault.execute(PULL_LEVERAGE)


def test_a29_a_change_nobody_executes_expires(sim, vault):
    """A change runs at most `redeem_wait` after its eta. Two changes wait from
    the same second. One starts in the last second, and the other expires one second
    later."""
    with boa.env.prank(OWNER):
        vault.propose(PULL_LEVERAGE, 40_000)
        vault.propose(ADD_DEX, 1)
    sim.advance(seconds=TIMELOCK + WAIT)
    vault.execute(PULL_LEVERAGE)
    sim.advance(seconds=1)
    with boa.reverts("expired"):
        vault.execute(ADD_DEX)
    assert vault.setting(PULL_LEVERAGE) == 40_000 and vault.listed_dexes() == []


def test_a29_an_instant_cut_cancels_a_waiting_raise_and_logs_it(vault):
    """A cut deletes a waiting raise of the same setting, so the raise cannot start
    later. The vault logs `Cancelled` only when a raise was waiting."""
    with boa.env.prank(OWNER):
        vault.propose(PULL_LEVERAGE, 40_000)
        vault.propose(PULL_LEVERAGE, 20_000)
        assert [e.id for e in logs(vault, "Cancelled")] == [PULL_LEVERAGE]
        vault.propose(PULL_LEVERAGE, 10_000)
        assert logs(vault, "Cancelled") == []
    assert vault.pending(PULL_LEVERAGE).eta == 0


def test_the_factory_checks_the_wait_the_timelock_the_mode_and_the_seed(sim, deployed):
    """A23: the timelock is at least `redeem_wait` plus 7 days, so a redeemer who asks
    to leave when a change is proposed is paid before it starts. The redemption wait is 1
    to 30 days, the fee at most 50%, and the mode standard (1) or unified (2)."""
    for reason, redeem_wait, timelock, mode, seed in (
        ("redeem wait", DAY - 1, TIMELOCK, 1, SEED),
        ("redeem wait", 30 * DAY + 1, 60 * DAY, 1, SEED),
        ("timelock", 7 * DAY, TIMELOCK - 1, 1, SEED),
        ("mode", 7 * DAY, TIMELOCK, 0, SEED),
        ("mode", 7 * DAY, TIMELOCK, 3, SEED),
        ("seed", 7 * DAY, TIMELOCK, 1, 10 * USDC - 1),
    ):
        with boa.reverts(reason):
            create(
                sim,
                deployed.factory,
                redeem_wait=redeem_wait,
                timelock=timelock,
                mode=mode,
                seed=seed,
            )
    for redeem_wait, fee in ((DAY, 5_000), (30 * DAY, 0)):  # each edge is allowed
        timelock = redeem_wait + 7 * DAY
        settings = [fee, *SETTINGS[1:]]
        create(
            sim,
            deployed.factory,
            redeem_wait=redeem_wait,
            timelock=timelock,
            settings=settings,
        )


def test_a40_the_fee_recipient_is_fixed_at_deploy(sim, deployed):
    """A thief with the owner Safe cannot send the fee shares anywhere else. The fee
    is paid in shares, so the deploy checks that the recipient can hold them."""
    assert deployed.vault.fee_recipient() == MANAGER
    assert not hasattr(deployed.vault, "set_fee_recipient")
    with boa.reverts("not allowed"):
        create(sim, deployed.factory, fee_recipient=ZERO)


def test_a29_guardian_cancels_a_harmful_change(sim, vault):
    """A guardian or the owner cancels a pending change. A stranger cannot, or anyone
    could cancel every change the owner makes."""
    with boa.env.prank(OWNER):
        vault.propose(ADD_DEX, 1)
        vault.propose(PULL_LEVERAGE, 40_000)
    with boa.env.prank(STRANGER), boa.reverts("guardian"):
        vault.cancel(ADD_DEX)
    with boa.env.prank(OWNER):
        vault.cancel(PULL_LEVERAGE)
    with boa.env.prank(GUARDIAN):
        vault.cancel(ADD_DEX)
        with boa.reverts("not pending"):
            vault.cancel(ADD_DEX)
    sim.advance(seconds=TIMELOCK)
    with boa.reverts("not ready"):
        vault.execute(ADD_DEX)
    assert vault.listed_dexes() == []


def test_a32_the_owner_removes_a_hostile_guardian_at_once(sim, vault):
    """A guardian stops the vault and stops it again after each new key. The owner
    removes that guardian immediately, with no timelock, and installs a new key. A
    guardian cannot change the guardians."""
    second = boa.env.generate_address("second guardian")
    with boa.env.prank(GUARDIAN), boa.reverts("owner"):
        vault.set_guardian(second, True)
    with boa.env.prank(OWNER):
        vault.set_guardian(second, True)
    [e] = logs(vault, "GuardianSet")
    assert (e.account, e.allowed) == (second, True)
    with boa.env.prank(GUARDIAN):
        vault.stop(SALT)
    with boa.env.prank(OWNER):
        vault.set_guardian(GUARDIAN, False)
    assert not vault.guardian(GUARDIAN) and vault.guardian(second)
    new_agent = boa.env.generate_address("new agent")
    install_agent(vault, new_agent)
    with boa.env.prank(GUARDIAN), boa.reverts("guardian"):
        vault.stop(SALT)
    assert vault.agent() == new_agent


def test_a31_the_owner_installs_an_agent_in_one_call(sim, deployed):
    """A stolen Safe is a compromise of the vault, so the vault has no second step
    for a new agent: the owner installs it immediately, and a guardian cannot. The owner
    may also be a guardian, and only a zero guardian is refused at deploy."""
    vault, factory = deployed.vault, deployed.factory
    new_agent = boa.env.generate_address("new agent")
    with boa.env.prank(GUARDIAN), boa.reverts("owner"):
        vault.approve_agent(new_agent)
    with boa.env.prank(OWNER):
        vault.approve_agent(new_agent)
        vault.set_guardian(OWNER, True)
        vault.stop(SALT)
    assert vault.guardian(OWNER) and vault.agent() == ZERO
    with boa.reverts("zero role"):
        create(sim, factory, guardian=ZERO)
    create(sim, factory, guardian=OWNER)


def test_story7_the_owner_installs_each_key_and_settle_never_adds_it_again(
    sim, deployed
):
    """Story 7: the OMS signs native orders, so HyperCore must know the key as the
    vault's agent. HyperCore drops an agent 90 days after its install, and a later
    add does not move that date, so settle never adds the key again. The owner
    installs each key, the first one after the account's activation."""
    vault = deployed.vault
    new_agent = boa.env.generate_address("new agent")
    install_agent(vault, new_agent)
    sim.advance()
    assert vault.agent() == new_agent
    assert sim.account(vault).agents["vault"] == str(new_agent).lower()
    adds = len([e for e in sim.events if e.name == "add_api_wallet"])
    for _ in range(3):
        settle(sim, vault)
    assert len([e for e in sim.events if e.name == "add_api_wallet"]) == adds
    assert sim.account(vault).agents["vault"] == str(new_agent).lower()


def test_approve_agent_sets_account_mode_before_adding_agent(sim, deployed):
    """A fresh vault's approve_agent queues set_abstraction before add_api_wallet in
    the same transaction, so the account enters its target mode before the OMS trades."""
    vault = vault_code.at(create(sim, deployed.factory, mode=2))
    sim.activate(vault)
    sim.publish()
    before = len(sim.events)
    with boa.env.prank(OWNER):
        vault.approve_agent(AGENT)
    sim.advance()
    names = [e.name for e in sim.events[before:]]
    assert names == ["set_abstraction", "add_api_wallet"]
    assert sim.account(vault).abstraction == 2
    assert sim.account(vault).agents["vault"] == str(AGENT).lower()


def test_a_new_vault_has_no_key_and_works_before_the_first_install(sim, deployed):
    """A vault with no HyperCore account cannot add an agent, so `create` takes none and
    `agent()` stays zero until the owner installs the first key. A deposit, a settle
    and a redemption need no key, and a check before the first install reports that
    no key trades."""
    vault = vault_code.at(create(sim, deployed.factory))
    assert vault.agent() == ZERO
    with boa.env.prank(OWNER), boa.reverts("not active"):
        vault.approve_agent(AGENT)
    sim.activate(vault)
    sim.set_hype(vault, HYPE)
    sim.publish()
    settle(sim, vault)
    give_usdc(sim, vault, ALICE)
    shares = deposit(sim, vault, ALICE, 1_000 * USDC)
    assert vault.convertToAssets(shares) >= 1_000 * USDC * 9_990 // 10_000
    redeem_and_wait(sim, vault, ALICE, shares)
    settle(sim, vault)
    settle(sim, vault)
    assert vault.maxRedeem(ALICE) == shares
    sim.set_perp(vault, dex=2, ntl_pos=10 * USDC)
    sim.publish()
    vault.check_dex(2, sender=STRANGER)
    [e] = logs(vault, "Stopped")
    assert e.agent_cleared and vault.agent() == ZERO
    assert sim.account(vault).agents == {}


def test_a24_an_agent_that_is_a_hypercore_user_or_zero_is_refused(sim, vault):
    user = boa.env.generate_address("hypercore user")
    sim.activate(user)
    sim.publish()
    for bad in (user, ZERO):
        with boa.env.prank(OWNER), boa.reverts("agent is a HyperCore user"):
            vault.approve_agent(bad)


def candidate(vault, salt=b"\x00" * 32):
    state = boa.env.evm.vm.state
    previous = state.get_ancestor_hash(state.block_number - 1)
    return (
        "0x"
        + keccak(
            encode(["address", "bytes32", "bytes32"], [vault.address, salt, previous])
        )[12:].hex()
    )


def test_a24_a_stop_installs_a_fresh_address_on_hypercore(sim, vault):
    """A guardian's stop forgets the key and installs the address that its salt
    derives in its place, so the old key stops trading on HyperCore immediately."""
    expected = candidate(vault, SALT)
    with boa.env.prank(GUARDIAN):
        vault.stop(SALT)
    [e] = logs(vault, "Rekeyed")
    assert str(e.replacement).lower() == expected
    sim.advance()
    assert sim.account(vault).agents["vault"] == expected.lower()


def test_a25_a_stop_holds_when_a_thief_takes_the_candidate(sim, vault):
    """A thief can make the derived address a HyperCore user first. The stop still
    forgets the key, and a second stop with a new random salt replaces it."""
    sim.activate(candidate(vault, SALT))
    sim.publish()
    with boa.env.prank(GUARDIAN):
        vault.stop(SALT)
    assert vault.agent() == ZERO
    assert (
        sim.account(vault).agents["vault"] == str(AGENT).lower()
    )  # the stolen key still trades
    salt = b"\x42" * 32
    expected = candidate(vault, salt)
    with boa.env.prank(GUARDIAN):
        vault.stop(salt)
    sim.advance()
    assert sim.account(vault).agents["vault"] == expected


def test_resume_reopens_deposits_but_not_trading(sim, vault):
    """A guardian or the owner stops the key, and a stranger cannot, or anyone could
    stop a healthy vault. Only the owner resumes deposits."""
    with boa.env.prank(STRANGER), boa.reverts("guardian"):
        vault.stop(SALT)
    with boa.env.prank(OWNER):
        vault.stop(SALT)
    [stopped] = logs(vault, "Stopped")
    assert (stopped.agent_cleared, stopped.reason) == (True, "guardian")
    with boa.env.prank(GUARDIAN), boa.reverts("owner"):
        vault.resume()
    with boa.env.prank(OWNER):
        vault.resume()
    assert [type(e).__name__ for e in vault.get_logs()] == ["Resumed"]
    assert not vault.deposits_stopped() and vault.agent() == ZERO
    request_deposit(vault, ALICE, 1_000 * USDC)
    settle(sim, vault)
    assert vault.maxDeposit(ALICE) == 1_000 * USDC


def test_ownership_moves_in_two_steps(vault):
    """The owner names the next owner, and nothing changes until it accepts."""
    new_owner = boa.env.generate_address("new owner")
    with boa.env.prank(STRANGER), boa.reverts("owner"):
        vault.transfer_ownership(new_owner)
    with boa.env.prank(OWNER):
        vault.transfer_ownership(new_owner)
    assert vault.owner() == OWNER and vault.pending_owner() == new_owner
    with boa.env.prank(STRANGER), boa.reverts("pending owner"):
        vault.accept_ownership()
    with boa.env.prank(new_owner):
        vault.accept_ownership()
    assert vault.owner() == new_owner and vault.pending_owner() == ZERO


def test_guardian_stop_keeps_redemptions_open(sim, vault):
    shares = deposit(sim, vault, ALICE, 10_000 * USDC)
    with boa.env.prank(GUARDIAN):
        vault.stop(SALT)
    redeem_and_wait(sim, vault, ALICE, shares)
    settle(sim, vault)
    settle(sim, vault)
    assert vault.maxRedeem(ALICE) == shares


# --- Share policy -------------------------------------------------------------------------


def test_a12_shares_move_freely_and_a_redemption_request_checks_the_policy(sim):
    """Only an approved wallet puts money in or asks for it back. Shares go anywhere
    in between, and a wallet the policy never approved must pass it to redeem."""
    policy = allowlist.deploy(OWNER)
    vault = make_vault(sim, policy.address).vault
    with boa.reverts("not allowed"):
        request_deposit(vault, ALICE, 1_000 * USDC)
    policy.add(ALICE, sender=OWNER)
    shares = deposit(sim, vault, ALICE, 5_000 * USDC)
    with boa.env.prank(ALICE):
        vault.transfer(BOB, shares // 2)
        vault.approve(CAROL, shares)
    with boa.env.prank(CAROL):
        vault.transferFrom(ALICE, BOB, shares // 4)
    for receiver in (ZERO, vault.address):
        with boa.env.prank(ALICE), boa.reverts("not allowed"):
            vault.transfer(receiver, 1)
    held = vault.balanceOf(BOB)
    with boa.env.prank(BOB), boa.reverts("not allowed"):
        vault.requestRedeem(held, BOB, BOB)
    policy.add(BOB, sender=OWNER)
    redeem_and_wait(sim, vault, BOB, held)
    settle(sim, vault)
    settle(sim, vault)
    assert claim_cash(vault, BOB) > 0


def test_a27_a_policy_that_drops_a_holder_never_holds_money_already_asked_for(sim):
    """Alice is dropped while a deposit and a redemption wait. Both are paid and
    claimed, and only her next request is refused."""
    policy = allowlist.deploy(OWNER)
    policy.add(ALICE, sender=OWNER)
    vault = make_vault(sim, policy.address).vault
    shares = deposit(sim, vault, ALICE, 5_000 * USDC)
    request_deposit(vault, ALICE, 1_000 * USDC)
    with boa.env.prank(ALICE):
        vault.requestRedeem(shares, ALICE, ALICE)
    policy.remove(ALICE, sender=OWNER)
    settle(sim, vault)
    owed = vault.maxMint(ALICE)
    assert owed > 0
    with boa.env.prank(BOB):
        vault.claim(ALICE)
    assert vault.balanceOf(ALICE) == owed
    with boa.env.prank(ALICE), boa.reverts("not allowed"):
        vault.requestRedeem(owed, ALICE, ALICE)
    sim.advance(seconds=WAIT + PERIOD)
    settle(sim, vault)
    settle(sim, vault)
    assert claim_cash(vault, ALICE) > 0


def test_a49_an_adder_only_adds_and_the_owner_removes():
    """A stolen adder key only adds wallets, and cannot add back a wallet the owner removed.
    The owner removes them and the adder, and only the owner adds a removed wallet again."""
    with boa.reverts("zero owner"):
        allowlist.deploy(ZERO)
    policy = allowlist.deploy(OWNER)
    policy.set_adder(CAROL, True, sender=OWNER)
    with boa.env.prank(CAROL):
        policy.add(ALICE)
        with boa.reverts("owner"):
            policy.remove(ALICE)
        with boa.reverts("owner"):
            policy.set_adder(BOB, True)
    assert policy.allowed(ALICE)
    policy.remove(ALICE, sender=OWNER)
    with boa.env.prank(CAROL), boa.reverts("removed"):
        policy.add(ALICE)
    assert not policy.allowed(ALICE)
    policy.set_adder(CAROL, False, sender=OWNER)
    with boa.env.prank(CAROL), boa.reverts("adder"):
        policy.add(BOB)
    assert not policy.allowed(BOB)
    policy.add(ALICE, sender=OWNER)
    assert policy.allowed(ALICE) and not policy.removed(ALICE)


def hip3_vault(sim, dexes=(1,), settings=SETTINGS):
    """A vault that lists HIP-3 DEX 1, where XYZ trades at $10 a coin."""
    add_hip3_dex(sim)
    return make_vault(sim, dexes=dexes, settings=settings).vault


def to_dex(sim, vault, dex, usd):
    """The OMS's agentSendAsset: vault USDC from DEX 0 to `dex`."""
    sim.set_perp(vault, usd=sim.perp(vault).usd - usd)
    sim.set_perp(vault, dex=dex, usd=sim.perp(vault, dex=dex).usd + usd)
    sim.publish()


def test_a_pull_takes_free_spot_then_each_dex_and_asks_only_what_is_short(sim):
    """$500 of USDC on HyperCore spot counts in the value, but $100 of it is
    on hold for an order, so $398 is free after the $2 reserve. DEX 0 holds $3,000
    and DEX 1 the rest. Alice's redemption of about $4,500 is due first, and Bob's is due
    five hours later, so his cash stays in the vault. At exactly two hours before Alice's due
    hour, settle pulls $398 from spot and $2,998 from DEX 0, each less 0.5%, and
    from DEX 1 exactly what is still short. plan() shows the same pulls first. A
    settle at Alice's due second fills her redemption."""
    vault = hip3_vault(sim)
    sim.set_spot(vault, 0, 500 * USDC * 100, hold=100 * USDC * 100)
    sim.publish()
    a = deposit(sim, vault, ALICE, 9_000 * USDC) // 2
    b = deposit(sim, vault, BOB, 1_000 * USDC)
    assert vault.last_value() == SEED + 10_500 * USDC
    assert sim.spot(vault)[0] == 500 * USDC * 100
    to_dex(sim, vault, 1, sim.perp(vault).usd - 3_000 * USDC)
    request_redeem(vault, ALICE, a)
    sim.advance(seconds=5 * PERIOD)
    request_redeem(vault, BOB, b)
    to_due(sim, vault, ALICE, hours=2)
    paid = a * (price(vault) * (10_000 - SPREAD) // 10_000) // SCALE
    need = (paid * 10_100 + 9_999) // 10_000
    spot, dex0 = 398 * USDC * 995 // 1_000, 2_998 * USDC * 995 // 1_000
    expected = [(SPOT_DEX, spot), (0, dex0), (1, need - spot - dex0)]
    plan = vault.plan()
    assert (plan.need, plan.short) == (need, need)
    assert [tuple(p) for p in plan.pulls] == expected
    vault.settle()
    sim.advance()
    assert pulls(sim) == expected
    for hours in (1, 0):  # the redemption fills in the settle at its due second
        to_due(sim, vault, ALICE, hours=hours)
        vault.settle()
        sim.advance()
    assert vault.maxRedeem(ALICE) == a and vault.maxRedeem(BOB) == 0


def test_the_value_counts_every_listed_dex(sim):
    """The vault holds $10,000, and $3,000 of it moves to DEX 1. That $3,000 still counts, so
    Bob's $1,000 buys about 1 share in 11 and not 1 in 8. In standard mode a HIP-3 deficit cannot draw on DEX 0, so DEX 1
    at -$500 counts as $0. A push fills a DEX 0 deficit, so DEX 0 at -$500 counts
    as -$500, and a new deposit does not pay for that loss."""
    vault = hip3_vault(sim)
    deposit(sim, vault, ALICE, 9_000 * USDC)
    to_dex(sim, vault, 1, 3_000 * USDC)
    bob = deposit(sim, vault, BOB, 1_000 * USDC)
    assert vault.last_value() == 11_000 * USDC
    assert vault.convertToAssets(bob) < 1_000 * USDC
    sim.set_perp(vault, dex=1, usd=-500 * USDC)
    sim.publish()
    settle(sim, vault)
    assert vault.last_value() == 8_000 * USDC
    sim.set_spot(vault, 0, 1_000 * USDC * 100)
    sim.set_perp(vault, dex=1, usd=7_500 * USDC)
    sim.set_perp(vault, dex=0, usd=-500 * USDC)
    sim.publish()
    settle(sim, vault)
    assert vault.last_value() == 8_000 * USDC


@pytest.mark.parametrize("hype", [0, 25_000])  # none, or less than one pull's gas
def test_pulls_with_no_gas_wait_and_pay_after_a_dollar(sim, hype):
    """The agent emptied DEX 0 and the vault cannot pay a pull's gas with HYPE, so
    each HIP-3 pull fails and the redemption waits. A $1 gift to DEX 0 then pays the gas,
    and the redemption fills."""
    sim.policy.evm_transfer_fee_hype_wei = 30_000
    vault = hip3_vault(sim)
    shares = deposit(sim, vault, ALICE, 9_000 * USDC)
    to_dex(sim, vault, 1, sim.perp(vault).usd)
    sim.set_hype(vault, hype)
    sim.publish()
    request_redeem(vault, ALICE, shares)
    to_due(sim, vault, ALICE, hours=2)
    for _ in range(4):
        settle(sim, vault)
    assert vault.maxRedeem(ALICE) == 0
    sim.set_perp(vault, usd=USDC)  # anyone's gift
    sim.publish()
    for _ in range(3):
        settle(sim, vault)
    assert vault.maxRedeem(ALICE) == shares


def test_the_smallest_seed_still_pays_the_last_redemption(sim):
    """The dead shares own the $2 that a pull leaves on HyperCore, so a vault
    with the smallest seed pays a depositor who takes out everything."""
    vault = make_vault(sim, seed=10 * USDC).vault
    shares = deposit(sim, vault, ALICE, 100 * USDC)
    request_redeem(vault, ALICE, shares)
    to_due(sim, vault, ALICE, hours=2)
    for _ in range(3):
        settle(sim, vault)
    assert vault.maxRedeem(ALICE) == shares
    assert claim_cash(vault, ALICE) > 99 * USDC


def test_a_first_pull_with_no_hype_pays_its_fee(sim, vault):
    """A new contract's first send out pays about $1.07 in USDC. CoreSim
    takes it as the USDC gas of a send with no HYPE. Positions leave $11 free on DEX
    0, so the pull asks $8.955 and leaves $2.045, which covers it."""
    sim.policy.evm_transfer_fee_usdc_fallback_wei = 107 * USDC
    shares = deposit(sim, vault, ALICE, 9_000 * USDC)
    sim.set_hype(vault, 0)
    sim.set_perp(vault, ntl_pos=29_967 * USDC, margin_used=9_989 * USDC)
    sim.publish()
    request_redeem(vault, ALICE, shares // 2)
    to_due(sim, vault, ALICE, hours=2)
    settle(sim, vault)
    assert pulls(sim, None) == pulls(sim) == [(0, 8_955_000)]


def test_each_dex_has_its_own_cap(sim):
    """Each DEX sends the smaller of what HyperCore lets leave and what keeps it at
    the 3x limit, less 0.5% for a tick. DEX 0 holds $6,000 behind $12,000 of
    positions: HyperCore lets $4,800 leave, and the limit lets $2,000. DEX 1 holds
    $4,000 behind $6,000 of XYZ that uses $3,000 of margin: the limit lets $2,000
    leave, and HyperCore lets only the $1,000 that is not used margin. Alice's
    $4,500 redemption gets $1,990 and $995."""
    vault = hip3_vault(sim)
    shares = deposit(sim, vault, ALICE, 9_000 * USDC)
    to_dex(sim, vault, 1, 4_000 * USDC)
    sim.set_perp(vault, dex=0, ntl_pos=12_000 * USDC, margin_used=600 * USDC)
    sim.set_perp(vault, dex=1, ntl_pos=6_000 * USDC, margin_used=3_000 * USDC)
    sim.publish()
    request_redeem(vault, ALICE, shares // 2)
    to_due(sim, vault, ALICE, hours=2)
    settle(sim, vault)
    assert pulls(sim) == [(0, 1_990 * USDC), (1, 995 * USDC)]
    assert vault.agent() == AGENT


def test_an_idle_dex_keeps_the_margin_that_dex_0_lacks(sim):
    """A $10,000 vault in standard mode holds $20,000 of BTC and ETH on DEX 0 behind
    $4,000, and $6,000 idle on DEX 1, 2x on a 3x limit. Alice redeems $6,000. DEX 0 is
    over its bound and sends nothing. Spot is empty, so DEX 1 keeps the $2,667 that
    DEX 0 lacks. If DEX 1 paid all $6,000, the holders who stay would be at 5x."""
    add_hip3_dex(sim)
    limit = 30_000
    vault = make_vault(sim, dexes=(1,), settings=[0, 5_000_000 * USDC, limit, 0]).vault
    alice = deposit(sim, vault, ALICE, 6_000 * USDC)
    deposit(sim, vault, BOB, 3_000 * USDC)
    sim.set_perp(
        vault, usd=4_000 * USDC, ntl_pos=20_000 * USDC, margin_used=1_000 * USDC
    )
    sim.set_perp(vault, dex=1, usd=6_000 * USDC)  # the OMS's agentSendAsset
    sim.set_position(vault, BTC, szi=10_000)  # $10,000
    sim.set_position(vault, ETH, szi=250_000)  # 2.5 ETH = $10,000
    sim.publish()
    settle(sim, vault)
    notional = 20_000 * USDC
    assert vault.last_value() == 10_000 * USDC
    request_redeem(vault, ALICE, alice)
    to_due(sim, vault, ALICE, hours=2)
    for _ in range(4):
        settle(sim, vault)
    assert vault.agent() == AGENT
    spare = 6_000 * USDC - (20_000 * USDC * 10_000 // limit + 1 - 4_000 * USDC)
    asked = pulls(sim, None)
    assert asked[0] == (1, spare - spare * 50 // 10_000), "DEX 1 pays its spare"
    assert {d for d, _ in asked} == {1} and sum(a for _, a in asked) <= spare
    value = vault.last_value()
    assert notional * 10_000 <= limit * value, (
        f"the holders who stay are at {notional / value:.2f}x"
    )


def test_spot_keeps_what_it_can_and_dex_0_keeps_the_rest(sim):
    """The mirror case. DEX 1 holds $20,000 of positions behind $4,000 and lacks
    $2,667 of its 3x margin. Spot holds $1,000 and keeps $998 of that after its $2
    reserve, and idle DEX 0 keeps the other $1,669. So DEX 0 pays $5,000 less its $2
    reserve, less $1,669, less the 0.5% buffer, and spot pays nothing."""
    add_hip3_dex(sim)
    limit = 30_000
    vault = make_vault(sim, dexes=(1,), settings=[0, 5_000_000 * USDC, limit, 0]).vault
    alice = deposit(sim, vault, ALICE, 6_000 * USDC)
    deposit(sim, vault, BOB, 3_000 * USDC)
    sim.set_spot(vault, 0, 1_000 * USDC * 100)
    sim.set_perp(vault, usd=5_000 * USDC)
    sim.set_perp(vault, dex=1, usd=4_000 * USDC, ntl_pos=20_000 * USDC)
    sim.publish()
    settle(sim, vault)
    assert vault.last_value() == 10_000 * USDC
    request_redeem(vault, ALICE, alice)
    to_due(sim, vault, ALICE, hours=2)
    settle(sim, vault)
    lack = 20_000 * USDC * 10_000 // limit + 1 - 4_000 * USDC
    spare = 5_000 * USDC - 2 * USDC - (lack - (1_000 * USDC - 2 * USDC))
    assert pulls(sim, None) == [(0, spare - spare * 50 // 10_000)]


def test_what_one_dex_cannot_keep_the_next_dex_keeps(sim):
    """DEX 1 holds $20,000 of positions behind $4,000 and lacks $2,667 of its 3x
    margin. Spot is empty. Idle DEX 0 keeps all it can spare, $998, and idle DEX 2
    keeps the other $1,669. So DEX 0 pays nothing, and DEX 2 pays $5,000 less $1,669,
    less the 0.5% buffer."""
    add_hip3_dex(sim)
    sim.add_perp_dex(2)
    sim.publish()
    limit = 30_000
    vault = make_vault(
        sim,
        dexes=(1, 2),
        settings=[0, 5_000_000 * USDC, limit, 0],
    ).vault
    alice = deposit(sim, vault, ALICE, 6_000 * USDC)
    deposit(sim, vault, BOB, 3_000 * USDC)
    sim.set_perp(vault, usd=1_000 * USDC)
    sim.set_perp(vault, dex=1, usd=4_000 * USDC, ntl_pos=20_000 * USDC)
    sim.set_perp(vault, dex=2, usd=5_000 * USDC)
    sim.publish()
    settle(sim, vault)
    assert vault.last_value() == 10_000 * USDC
    request_redeem(vault, ALICE, alice)
    to_due(sim, vault, ALICE, hours=2)
    settle(sim, vault)
    lack = 20_000 * USDC * 10_000 // limit + 1 - 4_000 * USDC
    spare = 5_000 * USDC - (lack - (1_000 * USDC - 2 * USDC))
    assert pulls(sim, None) == [(2, spare - spare * 50 // 10_000)]


def test_with_no_key_an_idle_dex_still_keeps_what_dex_0_lacks(sim):
    """After a stop, DEX 0 holds $20,000 behind $4,000, over the 3x limit, and
    nobody can sell. DEX 1 still keeps the $2,667 that DEX 0 lacks, so Alice's
    $6,000 redemption takes at most $3,333 and the holders who stay never pass 3x."""
    add_hip3_dex(sim)
    limit = 30_000
    vault = make_vault(sim, dexes=(1,), settings=[0, 5_000_000 * USDC, limit, 0]).vault
    alice = deposit(sim, vault, ALICE, 6_000 * USDC)
    deposit(sim, vault, BOB, 3_000 * USDC)
    sim.set_perp(
        vault, usd=4_000 * USDC, ntl_pos=20_000 * USDC, margin_used=1_000 * USDC
    )
    sim.set_perp(vault, dex=1, usd=6_000 * USDC)
    sim.set_position(vault, BTC, szi=10_000)
    sim.set_position(vault, ETH, szi=250_000)
    sim.publish()
    settle(sim, vault)
    with boa.env.prank(GUARDIAN):
        vault.stop(SALT)
    request_redeem(vault, ALICE, alice)
    to_due(sim, vault, ALICE, hours=2)
    for _ in range(4):
        settle(sim, vault)
    spare = 6_000 * USDC - (20_000 * USDC * 10_000 // limit + 1 - 4_000 * USDC)
    assert sum(a for _, a in pulls(sim)) <= spare
    assert 20_000 * USDC * 10_000 <= limit * vault.last_value()


def test_with_no_key_a_pull_follows_the_pull_cap(sim):
    """With no key nobody can sell, and a pull still follows the 3x pull cap. DEX 0
    holds $8,000 of BTC behind about $4,000, 2x, so it sends what lies above 3x.
    DEX 1 holds no position, so it pays the rest of Alice's redemption."""
    vault = hip3_vault(sim, settings=[0, 5_000_000 * USDC, 30_000, 0])
    shares = deposit(sim, vault, ALICE, 9_000 * USDC)
    to_dex(sim, vault, 1, 6_000 * USDC)
    sim.set_position(vault, BTC, szi=8_000)  # $8,000
    sim.set_perp(vault, ntl_pos=8_000 * USDC, margin_used=400 * USDC)
    sim.publish()
    with boa.env.prank(GUARDIAN):
        vault.stop(SALT)
    request_redeem(vault, ALICE, shares // 2)
    to_due(sim, vault, ALICE, hours=2)
    before = leverage(sim, vault)
    for _ in range(3):
        settle(sim, vault)
    assert vault.maxRedeem(ALICE) == shares // 2
    assert {dex for dex, _ in pulls(sim)} == {0, 1}
    assert before < leverage(sim, vault) <= 3


def test_cash_of_exactly_the_need_and_its_margin_stays(sim, vault):
    """Alice's $1,000 redemption is due in two hours, so the next settle needs $1,010
    with the 1% margin. The vault holds exactly $1,020.10 on HyperEVM, which is $1,010
    plus 1%. A push starts only above that, so a price wobble moves no cash."""
    deposit(sim, vault, ALICE, 9_000 * USDC)
    r_price = price(vault) * (10_000 - SPREAD) // 10_000
    request_redeem(vault, ALICE, -(-1_000 * USDC * SCALE // r_price))
    cash = 1_020_100_000
    sim.set_perp(vault, usd=sim.perp(vault).usd - cash)
    sim.usdc.mint(vault, cash)
    sim.publish()
    to_due(sim, vault, ALICE, hours=2)
    vault.settle()
    [e] = logs(vault, "Settled")
    assert vault.plan().need == 1_010 * USDC
    assert e.asked == 0 and sim.usdc.balanceOf(vault) == cash


def test_a_dex_keeps_its_margin_rounded_up(sim):
    """At a 1.0001x limit, $1,000.11 of positions on DEX 1 need $1,000.009999 and a
    fraction of margin, so DEX 1 keeps $1,000.01. It holds $9,500 and Alice redeems
    more than it can send, so its pull is its cap less 0.5%."""
    vault = hip3_vault(sim, settings=[*SETTINGS[:2], 10_001, SETTINGS[3]])
    shares = deposit(sim, vault, ALICE, 9_000 * USDC)
    to_dex(sim, vault, 1, 9_500 * USDC)
    sim.set_perp(vault, dex=1, ntl_pos=1_000_110_000)
    sim.publish()
    redeem_and_wait(sim, vault, ALICE, shares)
    cap = 9_500 * USDC - 1_000_010_000
    assert dict(vault.plan().pulls)[1] == cap - cap * 50 // 10_000


# --- Story 8: a long and short portfolio of many names ----------------------------------------


def test_story8_an_84_name_book_on_three_dexes_runs_through_a_redemption(sim):
    """A $1,001,000 vault holds 84 names, long and short in turn: 50 on DEX 0, 20 on
    DEX 1 and 14 on DEX 2, about $1,710,000 in all. The vault lists the two HIP-3
    DEXes and no name. The prices move, both fees come due, and Bob redeems
    $400,000, which settle pulls from all three DEXes. After every settle the value is
    the money in the accounts, each DEX stays inside the 3x limit, no check can
    fire, and the vault places no orders."""
    vault = hip3_vault(sim, dexes=(1, 2), settings=[2_000, 10**13, 30_000, 200])
    for user in (ALICE, BOB):
        request_deposit(vault, user, 500_000 * USDC)
    settle(sim, vault)
    bob = claim_shares(vault, BOB)
    to_dex(sim, vault, 1, 150_000 * USDC)
    to_dex(sim, vault, 2, 100_000 * USDC)
    # $24,000 a name on DEX 0 and $15,000 on each HIP-3 DEX, at $10 a coin
    names = [
        (dex, i) for dex, count in ((0, 50), (1, 20), (2, 14)) for i in range(count)
    ]
    portfolio = {
        dex * 10_000 + i: ((24_000 if dex == 0 else 15_000) * 10**4 * (-1) ** i, 100)
        for dex, i in names
    }
    hold(sim, vault, portfolio)
    high_water = vault.high_water_mark()

    def settle_and_check():
        accounts = [sim.perp(vault, dex=d) for d in range(3)]
        held = sim.usdc.balanceOf(vault.address)
        cash = held - vault.waiting_deposits() - vault.unclaimed_redemptions()
        value = (
            cash + sim.spot(vault)[0] // 100 + sum(a.account_value for a in accounts)
        )
        settle(sim, vault)
        (e,) = logs(vault, "Settled")
        paid = e.redeem_shares * e.price * (10_000 - SPREAD) // 10_000 // SCALE
        assert vault.last_value() == value + e.deposit_assets - paid
        owners = (ALICE, BOB, MANAGER, DEAD, vault.address)
        assert sum(vault.balanceOf(a) for a in owners) == vault.totalSupply()
        assert sim.usdc.balanceOf(vault.address) >= (
            vault.waiting_deposits() + vault.unclaimed_redemptions()
        )
        for dex in range(3):
            assert leverage_now(dex) <= 3
        assert vault.high_water_mark() >= high_water and orders(sim) == []
        assert vault.agent() == AGENT and not vault.deposits_stopped()
        with boa.reverts("no position"):
            vault.check_dex(3)
        return e

    def leverage_now(dex):
        account = sim.perp(vault, dex=dex)
        return account.ntl_pos / account.account_value

    settle_and_check()
    assert vault.last_value() == 1_001_000 * USDC
    # The daily move: each long gains 2% and each short loses 1%, $8,550 in all.
    for index, (szi, px) in portfolio.items():
        sim.set_price("mark_px", index, px + (2 if szi > 0 else 1))
    sim.publish()
    e = settle_and_check()
    assert vault.last_value() == 1_009_550 * USDC
    assert e.fee_shares > 0 and e.management_shares > 0
    request_redeem(vault, BOB, bob * 4 // 5)  # about $400,000
    to_due(sim, vault, BOB, hours=2)
    settle_and_check()  # two hours before: the pull
    assert [dex for dex, _ in pulls(sim)] == [0, 1, 2]
    settle_and_check()
    settle_and_check()  # due: the fill
    assert vault.maxRedeem(BOB) == bob * 4 // 5
    assert 400_000 * USDC < claim_cash(vault, BOB) < 410_000 * USDC

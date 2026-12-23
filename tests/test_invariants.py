"""Random depositor, redeemer, cash, trading and owner actions on CoreSim.

After every step the books must add up. A failed HyperCore action, a gift, a
market move, the fees or a stop must never break them, and the vault places no
orders.
"""

import os

import boa
import hypothesis.strategies as st
from boa.contracts.base_evm_contract import BoaError
from helpers import (
    ADD_DEX,
    ALICE,
    BOB,
    BTC,
    CAROL,
    CUTOFF,
    DEAD,
    DEPOSIT_LIMIT,
    ETH,
    FEE,
    GUARDIAN,
    MANAGEMENT_FEE,
    MANAGER,
    OWNER,
    PERIOD,
    PROTOCOL,
    PULL_LEVERAGE,
    SCALE,
    SEED,
    SETTINGS,
    SPREAD,
    TIMELOCK,
    USDC,
    WAIT,
    WALK,
    XYZ_INDEX,
    YEAR,
    ZERO,
    account_leverage,
    add_hip3_dex,
    claim_cash,
    claim_shares,
    give_usdc,
    install_sim,
    leverage,
    make_vault,
    request_deposit,
    request_redeem,
    settle,
)
from hypothesis import HealthCheck, assume, event, given, settings
from hypothesis.database import DirectoryBasedExampleDatabase
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule

DUST = [boa.env.generate_address(f"dust {i}") for i in range(6)]  # small redemptions
MALLORY = boa.env.generate_address("mallory")  # never an operator
USERS = [ALICE, BOB, CAROL, *DUST]
BPS = 10_000
# The machine deploys at the highest fees, and cuts can lower them.
MAX_FEE = 5_000
MAX_MANAGEMENT_FEE = 500
# 1 wei to the $5M deposit limit, spread evenly over the decades, so a deposit
# batch of any size is priced often.
amounts = st.integers(0, 12).flatmap(lambda d: st.integers(10**d, 5 * 10**d))


class VaultMachine(RuleBasedStateMachine):
    mode = 1  # the HyperCore account mode: 1 standard, 2 unified

    def __init__(self):
        super().__init__()
        self.sim = install_sim()
        add_hip3_dex(self.sim)
        deployed = make_vault(
            self.sim,
            dexes=(1,),
            settings=[MAX_FEE, *SETTINGS[1:3], MAX_MANAGEMENT_FEE],
            mode=self.mode,
            protocol_fee=1_000,
        )
        self.vault = deployed.vault
        for user in USERS:
            give_usdc(self.sim, self.vault, user, 10_000_000 * USDC)
        for user in DUST:
            self.vault.requestDeposit(50 * USDC, user, user, sender=user)
        request_deposit(self.vault, ALICE, 10_000 * USDC)
        self.money_in = (
            SEED + 10_000 * USDC + 50 * USDC * len(DUST)
        )  # seed, deposits, market gains and gifts
        self.paid_out = 0
        self.agent = (
            self.vault.agent()
        )  # the key that the last guardian call left, or zero
        self.hidden = False  # the key holds a position on the unlisted DEX 2
        self.asked = {}  # when each user last asked to redeem
        # The shares that wait in each redemption hour, from the machine's own requests and
        # the shares each settle logged as filled. It never reads the vault's `redeem_batch`.
        self.waiting = {}
        self.keys = 0  # keys a guardian installed
        # The price each deposit batch and each redemption hour must get, from the price
        # its settle logged. The test checks the claims against these, not the vault's.
        self.d_price = {}
        self.r_price = {}
        self.deposit_times = {}  # when each deposit request in a batch was made
        self.supply = self.vault.totalSupply()
        # The first claims go through the checked paths, so every sequence checks
        # a deposit() claim.
        self.settle(False)
        v = self.vault
        self._claims(
            v.deposit, 10_000 * USDC, ALICE, sender=ALICE, deposit=(ALICE, ALICE)
        )
        for user in DUST:
            self._claims(v.claim, user, sender=user, deposit=(user, user))
        self.request_redeem(ALICE, 50)  # a redemption waits from step one
        self.high_water_mark = v.high_water_mark()

    def teardown(self):
        self.sim.close()

    def _now(self) -> int:
        return boa.env.evm.patch.timestamp

    def _try(self, fn, *args, sender=None) -> bool:
        try:
            with boa.env.prank(sender or boa.env.eoa):
                fn(*args)
            return True
        except BoaError:
            return False

    def _pick(self, i, has) -> str:
        """The i-th user for whom `has` is not 0, so most calls succeed. With no such
        user, any user, so the call also tests its guard."""
        users = [u for u in USERS if has(u)] or USERS
        return users[i % len(users)]

    def _claims(
        self, fn, *args, sender, deposit=None, redemption=None, sent=0, up=False
    ) -> bool:
        """Call fn, which can claim the deposit of deposit[0] into deposit[1]
        and the redemption of redemption[0] into redemption[1]. Each
        claim pays what the request is worth at the price of the reference settle. Every
        call rounds the paid side down, except that mint and withdraw (`up`) round the
        spent side up (vault.md). `sent` is the shares the call takes from deposit[1]."""
        v, usdc = self.vault, self.sim.usdc
        if deposit:
            d = v.deposit_request(deposit[0]).batch, v.maxDeposit(deposit[0])
            shares = v.balanceOf(deposit[1]) - sent
        if redemption:
            r = v.redeem_request(redemption[0]).batch, v.maxRedeem(redemption[0])
            cash = usdc.balanceOf(redemption[1])
        if not self._try(fn, *args, sender=sender):
            return False
        if deposit:
            spent, got = (
                d[1] - v.maxDeposit(deposit[0]),
                v.balanceOf(deposit[1]) - shares,
            )
            if spent or got:
                p = self.d_price[d[0]]
                if up:
                    assert spent == -(-got * p // SCALE), "a mint spent the wrong USDC"
                else:
                    assert got == spent * SCALE // p, (
                        "a deposit claim paid the wrong shares"
                    )
                event("a claim paid a deposit")
        if redemption:
            spent, got = (
                r[1] - v.maxRedeem(redemption[0]),
                usdc.balanceOf(redemption[1]) - cash,
            )
            if spent or got:
                p = self.r_price[r[0]]
                if up:
                    assert spent == -(-got * SCALE // p), (
                        "a withdraw spent the wrong shares"
                    )
                else:
                    assert got == spent * p // SCALE, (
                        "a redemption claim paid the wrong USDC"
                    )
                event("a claim paid a redemption")
            self.paid_out += got
        return True

    # --- depositors and redeemers ---

    @rule(user=st.sampled_from(USERS), amount=amounts)
    def request_deposit(self, user, amount):
        v = self.vault
        if self._claims(
            v.requestDeposit, amount, user, user, sender=user, deposit=(user, user)
        ):
            self.money_in += amount
            batch = v.deposit_request(user).batch
            self.deposit_times.setdefault(batch, []).append(self._now())

    @rule(user=st.sampled_from(USERS), amount=amounts, into=st.integers(0, CUTOFF))
    def deposit_inside_the_cutoff(self, user, amount, into):
        """A4: a deposit request within CUTOFF of the next settle."""
        due = self.vault.last_settle() + PERIOD - into
        self.sim.advance(seconds=max(due - self._now(), 1))
        self.request_deposit(user, amount)

    @rule(user=st.sampled_from(USERS), pct=st.integers(1, 100), spender=st.booleans())
    def request_redeem(self, user, pct, spender=False):
        """A holder asks to redeem, or Carol asks for the holder's shares with an
        allowance and becomes the controller."""
        v = self.vault
        spender = spender and user != CAROL
        controller = CAROL if spender else user
        shares = v.balanceOf(user) * pct // 100
        if spender:
            v.setOperator(CAROL, False, sender=user)  # an operator spends no allowance
            v.approve(CAROL, shares, sender=user)
        waiting = v.pendingRedeemRequest(0, controller)
        batch = v.redeem_request(controller).batch
        hour = (self._now() + WAIT) // PERIOD + 1  # The clock hour after the wait
        ok = shares and self._claims(
            v.requestRedeem,
            shares,
            controller,
            user,
            sender=controller,
            deposit=(user, user),
            redemption=(controller, controller),
            sent=shares,
        )
        # Story 5: nobody can stop a redemption request that waits behind no other.
        assert ok or not shares or waiting, "a redemption request reverted"
        if ok:
            assert v.allowance(user, CAROL) == 0 or not spender
            self.asked[controller] = self._now()
            assert v.redeem_request(controller).batch == hour
            self.waiting[hour] = self.waiting.get(hour, 0) + shares
            # A7: a waiting redemption takes more only in its own hour, and never moves.
            assert not waiting or batch == hour
        elif shares and waiting:
            event("a second redemption was refused")

    @rule(
        i=st.integers(0, len(USERS) - 1),
        mint=st.booleans(),
        explicit_controller=st.booleans(),
        pct=st.integers(0, 101),
        to=st.sampled_from([None, BOB, CAROL]),
        operator=st.booleans(),
    )
    def claim_shares(self, i, mint, explicit_controller, pct, to, operator):
        """Story 6: both claim selectors spend the controller's unclaimed deposit, into
        any receiver, by the controller or its operator. One more than is unclaimed
        reverts."""
        v = self.vault
        user = self._pick(i, v.maxDeposit)
        fn, maximum = (
            (v.mint, v.maxMint(user)) if mint else (v.deposit, v.maxDeposit(user))
        )
        sender = CAROL if operator else user
        args = (maximum + 1 if pct > 100 else maximum * pct // 100, to or user)
        if explicit_controller or operator:
            args += (user,)
        v.setOperator(CAROL, operator, sender=user)
        ok = self._claims(fn, *args, sender=sender, deposit=(user, to or user), up=mint)
        assert not ok or pct <= 100, "a claim took more than was unclaimed"

    @rule(
        i=st.integers(0, len(USERS) - 1),
        by_assets=st.booleans(),
        pct=st.integers(0, 101),
        to=st.sampled_from([None, BOB, CAROL]),
        operator=st.booleans(),
    )
    def claim_cash(self, i, by_assets, pct, to, operator):
        """redeem and withdraw spend an unclaimed redemption, into any receiver, by the
        controller or its operator. withdraw rounds the shares up, so it can leave
        dust. One more than is unclaimed reverts."""
        v = self.vault
        user = self._pick(i, v.maxRedeem)
        fn, maximum = (
            (v.withdraw, v.maxWithdraw(user))
            if by_assets
            else (v.redeem, v.maxRedeem(user))
        )
        v.setOperator(CAROL, operator, sender=user)
        ok = self._claims(
            fn,
            maximum + 1 if pct > 100 else maximum * pct // 100,
            to or user,
            user,
            sender=CAROL if operator else user,
            redemption=(user, to or user),
            up=by_assets,
        )
        assert not ok or pct <= 100, "a claim took more than was unclaimed"

    @rule(i=st.integers(0, len(USERS) - 1))
    def anyone_claims(self, i):
        """Story 6: a keeper claims a controller's unclaimed deposit and
        redemption, and that claim never reverts."""
        v = self.vault
        user = self._pick(i, lambda u: v.maxDeposit(u) + v.maxRedeem(u))
        ok = self._claims(
            v.claim, user, sender=CAROL, deposit=(user, user), redemption=(user, user)
        )
        assert ok or not v.maxDeposit(user) + v.maxRedeem(user), "a claim reverted"

    @rule(i=st.integers(0, len(USERS) - 1))
    def a_stranger_acts_for_a_controller(self, i):
        """A10: with no operator approval, nobody requests, claims or cancels for
        another controller."""
        v = self.vault
        user = USERS[i]
        for fn, *args in (
            (v.requestDeposit, 1, user, MALLORY),
            (v.requestRedeem, 1, user, MALLORY),
            (v.deposit, 1, MALLORY, user),
            (v.mint, 1, MALLORY, user),
            (v.redeem, 1, MALLORY, user),
            (v.withdraw, 0, MALLORY, user),
            (v.cancel_deposit, MALLORY, user),
        ):
            with boa.reverts("not operator"):
                fn(*args, sender=MALLORY)

    @rule(
        source=st.sampled_from(USERS),
        to=st.sampled_from([*USERS, ZERO]),
        pct=st.integers(0, 100),
        allowance=st.booleans(),
    )
    def transfer_shares(self, source, to, pct, allowance):
        """A holder sends shares, or Carol sends them with an allowance. ERC-20: the
        exact amount moves, and nothing goes to the zero address."""
        v = self.vault
        shares = v.balanceOf(source) * pct // 100
        before = v.balanceOf(source), v.balanceOf(to)
        if allowance:
            v.approve(CAROL, shares, sender=source)
            ok = self._try(v.transferFrom, source, to, shares, sender=CAROL)
        else:
            ok = self._try(v.transfer, to, shares, sender=source)
        assert ok == (to != ZERO), "a transfer failed or reached the zero address"
        if ok and source != to:
            assert v.balanceOf(source) == before[0] - shares
            assert v.balanceOf(to) == before[1] + shares

    @precondition(
        lambda self: self.vault.deposits_stopped() and self.vault.waiting_deposits()
    )
    @rule(i=st.integers(0, len(USERS) - 1))
    def cancel_deposit(self, i):
        """Story 4: while deposits are stopped, a depositor who waits always takes
        the USDC back."""
        user = self._pick(i, lambda u: self.vault.pendingDepositRequest(0, u))
        waiting = self.vault.pendingDepositRequest(0, user)
        assert self._try(self.vault.cancel_deposit, user, user, sender=user)
        self.money_in -= waiting
        event("a depositor cancelled")

    @rule(x=st.one_of(st.integers(0, 10**12), st.integers(0, 2**128)))
    def convert_never_profits(self, x):
        """ERC-4626: convertToShares and convertToAssets round down, so no round
        trip gains, and neither reverts."""
        v = self.vault
        assert v.convertToAssets(v.convertToShares(x)) <= x
        assert v.convertToShares(v.convertToAssets(x)) <= x

    # --- settle and HyperCore ---

    def _books(self) -> tuple[int, int]:
        """The HyperEVM cash and the value that settle reads now, from CoreSim and USDC.
        In standard mode a HIP-3 DEX below 0 reads as 0."""
        v, sim = self.vault, self.sim
        perp = sim.perp(v).account_value
        for dex in v.listed_dexes():
            hip3 = sim.perp(v, dex=dex).account_value
            perp += max(hip3, 0) if self.mode == 1 else hip3
        held = sim.usdc.balanceOf(v.address)
        cash = held - min(held, v.waiting_deposits() + v.unclaimed_redemptions())
        return cash, max(cash + sim.spot(v)[0] // 100 + perp, 0)

    @rule(
        fail=st.booleans(),
        late=st.sampled_from([0, 0, 2 * PERIOD, 6 * PERIOD, (WALK + 2) * PERIOD]),
    )
    def settle(self, fail, late=0):
        """A settle on time, two hours after the last one, or after an outage longer
        than one walk. Each settle must give exactly the result of the steps in
        vault.md, worked out here from the machine's own books, gains or losses."""
        self.sim.advance(seconds=max(self.vault.last_settle() + late - self._now(), 1))
        if fail:
            self.sim.fail_next("send_asset")  # HyperCore refuses the pull
        v = self.vault
        supply, high_water, rate = v.totalSupply(), v.high_water_mark(), v.setting(FEE)
        yearly, last = v.setting(MANAGEMENT_FEE), v.last_settle()
        last_value = v.last_value()
        d_batch = v.deposit_batch()
        d_total = v.deposit_total(d_batch)
        was_stopped = v.deposits_stopped()
        # The management fee stops one hour after the oldest waiting redemption fell due.
        stop = (min(self.waiting) + 1) * PERIOD if self.waiting else 2**256
        limit = v.setting(PULL_LEVERAGE) / 10_000
        bounds = [max(limit, leverage(self.sim, v, dex)) for dex in (0, 1)]
        account = max(limit, account_leverage(self.sim, v))
        paid = (v.balanceOf(MANAGER), v.balanceOf(PROTOCOL))
        cash, value = self._books()
        adds = len([e for e in self.sim.events if e.name == "add_api_wallet"])
        settle(self.sim, v)
        logs = v.get_logs()  # before any other call clears them
        # Only the owner and a stop install a key. Settle never adds one.
        assert len([e for e in self.sim.events if e.name == "add_api_wallet"]) == adds
        self.sim._forced.clear()  # a refusal this settle did not use fails no later one
        now = v.last_settle()
        # A pull never raises a DEX's leverage above the larger of the limit and
        # where it stood, with or without a key. Nothing else moves between the read
        # above and this one.
        for dex, bound in enumerate(bounds):
            assert leverage(self.sim, self.vault, dex) <= bound + 2e-4, (
                "a redemption levered up a DEX"
            )
        # In unified mode no DEX sends, so a pull from spot must keep the account
        # under the same bound.
        if self.mode == 2:
            assert account_leverage(self.sim, self.vault) <= account * 1.000001, (
                "a redemption levered up the account"
            )
        (e,) = [e for e in logs if type(e).__name__ == "Settled"]

        # The management fee, for the seconds up to `stop`, capped at 1 year, on the lower value.
        total = supply
        seconds = min(max(min(now, stop) - last, 0), YEAR)
        fee = min(value, last_value) * yearly * seconds // (BPS * YEAR)
        if fee:
            total += fee * total // (value - fee)
        management = total - supply
        if seconds < now - last:
            event("a redemption was late during a settle's period")
        # The performance fee above the high-water mark, on the supply after the management fee.
        price = value * SCALE // total
        if price > high_water:
            fee = (price - high_water) * total // SCALE * rate // BPS
            total += fee * total // (value - fee)
            price = value * SCALE // total
            high_water = price
        assert (e.management_shares, e.fee_shares, e.price) == (
            management,
            total - supply - management,
            price,
        ), "settle took the wrong fees"
        if management:
            event("a settle took a management fee")
        if total > supply + management:
            event("a settle took a fee")
        # The manager and the protocol split exactly each fee, so holders pay the same.
        to_protocol = v.balanceOf(PROTOCOL) - paid[1]
        assert to_protocol == sum(
            s * v.protocol_fee() // 10_000 for s in (e.management_shares, e.fee_shares)
        ), "protocol share"
        assert v.balanceOf(MANAGER) - paid[0] + to_protocol == total - supply

        # The deposit batch gets the price plus the spread, unless deposits are
        # stopped. Settle stops them when post-fee price is below BPS // SPREAD.
        # P1: the batch holds no request made within CUTOFF of this settle.
        stopped = was_stopped or price < BPS // SPREAD
        assert v.deposits_stopped() == stopped, "settle stopped deposits wrongly"
        if not stopped:
            if d_total > 0:
                self.d_price[d_batch] = price * (BPS + SPREAD) // BPS
                assert v.deposit_price(d_batch) == self.d_price[d_batch], (
                    "deposit price"
                )
                total += d_total * SCALE // self.d_price[d_batch]
                value += d_total
                cash += d_total
            else:
                assert v.deposit_price(d_batch) == 0, "empty deposit batch wrote price"
            for t in self.deposit_times.pop(d_batch, []):
                assert t + CUTOFF < now, "a request inside the cutoff was priced"
            event("a settle priced a deposit batch")
        assert v.deposit_batch() == d_batch + (not stopped)

        # Whole hours, oldest first, at most WALK, only due hours whose cash is on
        # HyperEVM. Each gets the price minus the spread.
        r_price = price * (BPS - SPREAD) // BPS
        filled = 0
        for hour in sorted(self.waiting)[:WALK]:
            due = self.waiting[hour] * r_price // SCALE
            if hour * PERIOD > now or due > cash or r_price == 0:
                break
            self.r_price[hour] = r_price
            assert v.redeem_price(hour) == r_price, "redemption price"
            filled += self.waiting.pop(hour)
            cash -= due
            value -= min(due, value)
            event("a settle filled a redemption")
        assert e.redeem_shares == filled, "settle filled the wrong hours"
        total -= filled
        # The high-water mark scales proportionally with the spread, so no later fee
        # takes it and a batch never shrinks the percentage recovery needed.
        after = value * SCALE // total
        before_hwm = high_water
        if after > price:
            assert price >= 2, "batch filled below minimum redemption price"
            uint256_max = (1 << 256) - 1
            high_water = (
                uint256_max
                if high_water * after > uint256_max
                else -(-high_water * after // price)
            )
            event("the spread scaled the high-water mark")
        assert (v.last_value(), v.totalSupply(), v.high_water_mark()) == (
            value,
            total,
            high_water,
        ), "settle differs from the steps in vault.md"
        if after > price and v.high_water_mark() < (1 << 256) - 1:
            assert (
                (v.high_water_mark() - 1) * price
                < before_hwm * after
                <= v.high_water_mark() * price
            )
        self.supply = total
        if r_price == 0:
            assert e.asked == 0, "settle moved cash at zero redeem price"
        if e.asked < 0:
            # A pull is only for redemptions due within two periods.
            assert min(self.waiting) * PERIOD <= now + 2 * PERIOD
            event("a settle pulled")

    @rule(pct=st.integers(0, 150))
    def margin(self, pct):
        """Open positions tie up part of the perp account as margin. A loss can leave
        the account worth less than the margin it uses."""
        perp = self.sim.perp(self.vault)
        self.sim.set_perp(
            self.vault, margin_used=max(perp.account_value, 0) * pct // 100
        )
        self.sim.publish()

    @precondition(lambda self: self.vault.agent() != ZERO)
    @rule(index=st.sampled_from([BTC, ETH, XYZ_INDEX]), pct=st.integers(0, 100))
    def trade(self, index, pct):
        """The key holds up to the pull cap times the vault value in one market.
        The vault limits no position, so three markets can add up to more."""
        v = self.vault
        room = v.setting(PULL_LEVERAGE) * v.last_value() // BPS
        self._hold(index, room // self.sim.live.mark_px[index] * pct // 100)

    def _hold(self, index, szi):
        """Set a position, and the notional HyperCore shows for it on its DEX."""
        self.sim.set_position(self.vault, index, szi=szi)
        me = str(self.vault.address).lower()
        for dex, markets in ((0, (BTC, ETH)), (1, (XYZ_INDEX,))):
            ntl = sum(
                abs(self.sim.live.positions.get((me, m), (0,))[0])
                * self.sim.live.mark_px[m]
                for m in markets
            )
            self.sim.set_perp(self.vault, dex=dex, ntl_pos=ntl)
        self.sim.publish()

    @rule(seconds=st.integers(1, 2 * PERIOD))
    def advance(self, seconds):
        self.sim.advance(seconds=seconds)

    @precondition(lambda self: self.vault.waiting_redemptions() > 0)
    @rule(hours=st.integers(0, 3), settles=st.integers(0, 4), fail=st.booleans())
    def near_due(self, hours, settles, fail):
        """Story 3: move to a few hours before the oldest redemption comes due and settle
        each hour, so the settles pull late and fill, or find the cash short."""
        oldest = min(
            self.vault.redeem_request(u).batch
            for u in USERS
            if self.vault.pendingRedeemRequest(0, u)
        )
        self.sim.advance(seconds=max((oldest - hours) * PERIOD - self._now(), 1))
        for i in range(settles):
            self.settle(fail and i == 0)

    @precondition(lambda self: self.vault.waiting_redemptions() > 0)
    @rule()
    def outwait(self):
        """Story 14: the margin holds all the cash when the oldest redemption comes due, so
        the next settles find it short, and the redemption waits."""
        self.near_due(2, 0, False)
        for _ in range(6):
            self.margin(100)
            self.settle(False)

    @precondition(lambda self: self.vault.waiting_redemptions() > 0)
    @rule()
    def outage(self):
        """Every waiting redemption comes due with no settle."""
        self.sim.advance(seconds=WAIT + PERIOD)

    @rule(hours=st.integers(1, len(DUST)))
    def small_redemptions(self, hours):
        """A small redemption joins each hour, from a holder with none waiting."""
        for _ in range(hours):
            for user in DUST:
                if not self.vault.pendingRedeemRequest(0, user):
                    self.request_redeem(user, 20)
                    break
            self.settle(False)

    @precondition(
        lambda self: self.vault.agent() != ZERO and self.vault.waiting_redemptions() > 0
    )
    @rule()
    def manager_frees_the_cash(self):
        """Story 14: once every waiting redemption is due, the manager closes every position
        and frees the margin on both DEXes. The vault then pays the oldest redemption within
        four settles: a pull, a second pull for a tick, and the fill."""
        self.outage()
        oldest = min(self.waiting)
        for m in (BTC, ETH, XYZ_INDEX):
            self.sim.set_position(self.vault, m, szi=0)
        for dex in (0, 1):
            self.sim.set_perp(self.vault, dex=dex, ntl_pos=0, margin_used=0)
        self.sim.publish()
        for _ in range(4):
            self.settle(False)
            if oldest not in self.waiting:
                event("the manager freed the cash and the oldest redemption was paid")
                return
        assert self.vault.last_value() == 0, "a freed redemption was not paid"

    @rule(dex=st.sampled_from([0, 1]), bps=st.integers(-15_000, 3_000))
    def market_move(self, dex, bps):
        """A price move of -150% to +30% of one DEX's value, so a DEX can go below 0.
        A move on a DEX with no value moves DEX 0, or nothing."""
        if self.sim.perp(self.vault, dex=dex).account_value <= 0:
            dex = 0
        value = max(self.sim.perp(self.vault, dex=dex).account_value, 0)
        pnl = value * bps // 10_000
        self.sim.add_pnl(self.vault, unrealized=pnl, dex=dex)
        self.sim.publish()
        self.money_in += pnl

    @rule(amount=st.integers(1, 10_000 * USDC), on_core=st.booleans())
    def donate(self, amount, on_core):
        self.money_in += amount
        if on_core:
            spot = self.sim.spot(self.vault)[0]
            self.sim.set_spot(self.vault, 0, spot + amount * 100)
            self.sim.publish()
        else:
            self.sim.usdc.mint(self.vault.address, amount)

    @rule(pct=st.integers(1, 49))
    def dust_on_other_dex(self, pct):
        """A gift of USDC on an unlisted perp DEX, which the value does not count."""
        gift = self.vault.last_value() * pct // 10_000
        self.sim.set_perp(
            self.vault, dex=2, usd=self.sim.perp(self.vault, dex=2).usd + gift
        )
        self.sim.publish()

    @rule(pct=st.integers(1, 100), out=st.booleans())
    def oms_moves_margin(self, pct, out):
        """The agent's agentSendAsset between DEX 0 and the listed DEX 1. The
        money stays in the account, so no value moves, except that in standard mode
        USDC sent to DEX 1 below $0 pays its deficit, which is a loss."""
        source, target = (0, 1) if out else (1, 0)
        perp = self.sim.perp(self.vault, dex=source)
        amount = perp.free(source) * pct // 100
        self.sim.set_perp(self.vault, dex=source, usd=perp.usd - amount)
        self.sim.set_perp(
            self.vault,
            dex=target,
            usd=self.sim.perp(self.vault, dex=target).usd + amount,
        )
        self.sim.publish()

    @rule(dex=st.sampled_from([0, 1, 2, 3]))
    def call_checks(self, dex):
        """A18 and A33: anyone calls check_dex. Only the key's position on the
        unlisted DEX 2 stops deposits, again after each resume while it is held.
        Gifts, trades, price moves, cuts and late redemptions fire no check. The
        keeper's view never reverts."""
        self.vault.plan()
        fires = dex == 2 and self.hidden and not self.vault.deposits_stopped()
        assert self._try(self.vault.check_dex, dex, sender=MALLORY) == fires
        if fires:
            assert self.vault.deposits_stopped()
            event("a check stopped deposits while a position was hidden")

    @precondition(lambda self: self.vault.agent() == ZERO or not self.keys)
    @rule()
    def owner_installs_a_key(self):
        """A19: the owner installs a key in one call, even while a redemption is
        overdue. After a key replaces the first one, the owner installs a key only
        after a stop."""
        agent = boa.env.generate_address(f"key {self.keys}")
        if self._try(self.vault.approve_agent, agent, sender=OWNER):
            self.keys += 1
            self.agent = agent
            event("the owner installed a key")

    @precondition(lambda self: self.vault.agent() != ZERO)
    @rule(ntl=st.integers(0, 10**12))
    def key_trades_on_an_unlisted_dex(self, ntl):
        """A18: the key opens, resizes or closes a position on DEX 2, which the value
        does not count. Anyone then stops deposits for any size above 0, whichever
        key opened the position, and the key stays."""
        self.sim.set_perp(self.vault, dex=2, ntl_pos=ntl)
        self.sim.publish()
        self.hidden = ntl > 0
        self.call_checks(2)

    @rule()
    def owner_resumes(self):
        """Deposits reopen, and the key stays as it is. A4: a resume inside the cutoff
        reverts, so no waiting deposit chooses with the settle price in view."""
        early = self._now() + CUTOFF < self.vault.last_settle() + PERIOD
        assert self._try(self.vault.resume, sender=OWNER) == early

    @rule(allowed=st.booleans())
    def owner_sets_a_guardian(self, allowed):
        """A30 and A32: the owner adds or removes a guardian immediately, and nobody else
        can."""
        assert not self._try(self.vault.set_guardian, CAROL, allowed, sender=MALLORY)
        self.vault.set_guardian(CAROL, allowed, sender=OWNER)
        assert self.vault.guardian(CAROL) == allowed

    @rule(salt=st.binary(min_size=32, max_size=32))
    def guardian_stops(self, salt):
        """A stop never reverts, with any salt, and again while trading is
        already stopped."""
        self.vault.stop(salt, sender=GUARDIAN)
        self.agent = ZERO

    @rule(
        cut=st.sampled_from(
            [
                (FEE, SETTINGS[FEE]),
                (FEE, 0),
                (MANAGEMENT_FEE, 0),
                (DEPOSIT_LIMIT, 0),
                (PULL_LEVERAGE, 10_000),
            ]
        )
    )
    def owner_makes_an_instant_cut(self, cut):
        """Any instant settings change, to its most extreme value. Redemptions must still
        work, and the books must still add up, whatever the owner does."""
        self._try(self.vault.propose, *cut, sender=OWNER)

    @rule(
        raise_=st.sampled_from(
            [
                (DEPOSIT_LIMIT, SETTINGS[DEPOSIT_LIMIT]),
                (PULL_LEVERAGE, 50_000),
                (ADD_DEX, 3),
            ]
        )
    )
    def owner_raises_a_setting(self, raise_):
        """A raise of the pull cap or a new DEX waits the timelock, and every
        waiting redemption comes due first. Then anyone executes it, even while a
        redemption is late (A23). A deposit limit raise starts immediately."""
        self._try(self.vault.propose, *raise_, sender=OWNER)
        # A value at or below the setting starts immediately, a listed DEX is refused, and
        # nothing waits.
        if self.vault.pending(raise_[0]).eta:
            self.sim.advance(seconds=TIMELOCK)
            assert self._try(self.vault.execute, raise_[0]), "a due change failed"
            event("a timelocked change executed")

    # --- invariants ---

    @invariant()
    def never_more_money_than_came_in(self):
        """The value now, plus the waiting deposits, what the vault owes and what it
        paid out, never exceeds the money that came in. The value
        stops at 0, so a loss below that is added back. In standard mode a HIP-3 DEX
        below 0 reads as 0, so its loss is added back too."""
        hip3 = self.sim.perp(self.vault, dex=1).account_value
        perp = self.sim.perp(self.vault).account_value + (
            max(hip3, 0) if self.mode == 1 else hip3
        )
        spot = self.sim.spot(self.vault)[0] // 100
        held = self.sim.usdc.balanceOf(self.vault.address)
        value = max(
            held
            - self.vault.waiting_deposits()
            - self.vault.unclaimed_redemptions()
            + spot
            + perp,
            0,
        )
        shown = (
            value
            + self.vault.waiting_deposits()
            + self.vault.unclaimed_redemptions()
            + self.paid_out
        )
        floored = max(-hip3, 0) if self.mode == 1 else 0
        assert shown <= self.money_in + max(-perp, 0) + floored

    @invariant()
    def only_a_stop_or_an_install_changes_the_key(self):
        """No check, settle, gift, trade, price move or cut changes `agent`. Only
        a stop and the owner's install do."""
        assert self.vault.agent() == self.agent

    @invariant()
    def supply_moves_only_in_settle(self):
        """Only settle mints and burns shares."""
        assert self.vault.totalSupply() == self.supply

    @invariant()
    def the_vault_places_no_orders(self):
        """A34: no settle, check or call makes the vault trade."""
        assert not [e for e in self.sim.events if e.name == "limit_order"]

    @invariant()
    def no_redemption_is_priced_before_its_wait(self):
        """Settle prices a redemption `redeem_wait` or later after its latest request."""
        for user in USERS:
            if self.vault.maxRedeem(user):
                assert self._now() >= self.asked[user] + WAIT

    @invariant()
    def waiting_shares_are_the_unfilled_batches(self):
        """Every waiting share is in one unfilled hour, and while shares wait,
        `redeem_batch` is the oldest hour that holds them. So the pull and
        the fee stop see the oldest waiting redemption. Every waiting deposit
        counts in `waiting_deposits`."""
        if self.waiting:
            assert self.vault.redeem_batch() == min(self.waiting), (
                "redeem_batch is not the oldest waiting hour"
            )
        for hour, shares in self.waiting.items():
            assert self.vault.redeem_total(hour) == shares
        pending = sum(self.vault.pendingRedeemRequest(0, u) for u in USERS)
        waiting = sum(self.waiting.values())
        assert waiting == pending == self.vault.waiting_redemptions()
        deposits = sum(self.vault.pendingDepositRequest(0, u) for u in USERS)
        assert deposits == self.vault.waiting_deposits()

    @invariant()
    def every_claim_can_be_paid(self):
        """An unclaimed redemption is owed only cash that the vault holds on HyperEVM."""
        held = self.sim.usdc.balanceOf(self.vault.address)
        assert (
            held >= self.vault.waiting_deposits() + self.vault.unclaimed_redemptions()
        )
        assert (
            sum(self.vault.maxWithdraw(u) for u in USERS)
            <= self.vault.unclaimed_redemptions()
        )

    @invariant()
    def shares_add_up(self):
        holders = [*USERS, MANAGER, PROTOCOL, DEAD, self.vault.address]
        assert sum(self.vault.balanceOf(h) for h in holders) == self.vault.totalSupply()
        assert self.vault.balanceOf(ZERO) == 0
        waiting = self.vault.waiting_redemptions()
        unclaimed = sum(self.vault.maxMint(u) for u in USERS)
        assert self.vault.balanceOf(self.vault.address) >= waiting + unclaimed

    @invariant()
    def the_high_water_mark_never_falls(self):
        high_water = self.vault.high_water_mark()
        assert high_water >= self.high_water_mark
        self.high_water_mark = high_water


class UnifiedMachine(VaultMachine):
    mode = 2


# Eight independent shards in standard mode and four in unified mode, so
# pytest-xdist can run them on separate cores. FUZZ_EXAMPLES is the number of
# random sequences across the eight standard shards.
SHARDS = 8
for name, machine, shard in [
    *(("TestVault", VaultMachine, i) for i in range(SHARDS)),
    *(("TestUnified", UnifiedMachine, i) for i in range(SHARDS // 2)),
]:
    globals()[f"{name}{shard}"] = type(
        f"{name}{shard}",
        (machine.TestCase,),
        {
            "settings": settings(
                max_examples=max(
                    1, int(os.environ.get("FUZZ_EXAMPLES", "40")) // SHARDS
                ),
                stateful_step_count=40,
                deadline=None,
                # A failing sequence is rare, so save it for a replay and print the command.
                database=DirectoryBasedExampleDatabase(
                    os.environ.get("FUZZ_DB", ".hypothesis/examples")
                ),
                print_blob=True,
                suppress_health_check=[HealthCheck.too_slow],
            )
        },
    )


def test_round_trip_never_profits(sim):
    """Deposit and redemption with no market move: never more out than in."""
    vault = make_vault(sim).vault
    give_usdc(sim, vault, ALICE, 10**12)
    for amount in (1, 7, 10**6, 123_456_789, 10**12):
        before = sim.usdc.balanceOf(ALICE)
        request_deposit(vault, ALICE, amount)
        settle(sim, vault)
        shares = claim_shares(vault, ALICE)
        request_redeem(vault, ALICE, shares)
        sim.advance(seconds=WAIT + PERIOD)
        # A pull leaves 0.5% for a tick, so a redemption of most of the vault needs a
        # second pull before the fill.
        for _ in range(3):
            settle(sim, vault)
        assert vault.maxRedeem(ALICE) == shares
        claim_cash(vault, ALICE)
        assert sim.usdc.balanceOf(ALICE) <= before


@settings(
    max_examples=max(10, int(os.environ.get("FUZZ_EXAMPLES", "40")) // 8),
    deadline=None,
    database=None,
)
@given(
    gift=st.integers(0, 4_000_000 * USDC),
    on_core=st.booleans(),
    victim=st.one_of(st.integers(1, 10**4), st.integers(10**4, 10**12)),
)
def test_a_gift_to_a_new_vault_costs_the_next_depositor_nothing(gift, on_core, victim):
    """A5: at the $10 minimum seed, a gift on HyperEVM or HyperCore spot before the
    first deposit costs a depositor of 1 wei to $1M, who deposits and then redeems,
    no more than the two spreads and 2 wei."""
    sim = install_sim()
    try:
        vault = make_vault(
            sim, seed=10 * USDC, settings=[3_000, 6_000_000 * USDC, 30_000, 0]
        ).vault
        if on_core:
            sim.set_spot(vault, 0, sim.spot(vault)[0] + gift * 100)
            sim.publish()
        else:
            sim.usdc.mint(vault.address, gift)
        settle(sim, vault)
        give_usdc(sim, vault, ALICE, victim)
        request_deposit(vault, ALICE, victim)
        settle(sim, vault)
        shares = claim_shares(vault, ALICE)
        assume(shares > 0)
        request_redeem(vault, ALICE, shares)
        sim.advance(seconds=WAIT + PERIOD)
        for _ in range(4):
            settle(sim, vault)
        assume(vault.maxRedeem(ALICE))
        got = claim_cash(vault, ALICE)
        assert got * BPS >= victim * (BPS - 2 * SPREAD) - 2 * BPS
    finally:
        sim.close()

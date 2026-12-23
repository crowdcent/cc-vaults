# pragma version 0.4.3
# SPDX-License-Identifier: AGPL-3.0-only
# pragma evm-version cancun
# pragma optimize codesize
# pragma nonreentrancy on
"""
@title Vault on HyperCore
@notice Depositors pay in USDC and get shares. An agent key trades the USDC on the
        vault's own HyperCore account, and the key cannot withdraw. Deposits and redemptions
        follow ERC-7540: request, settle, claim. Once an hour anyone calls `settle()`.
        Settle reads the vault value from HyperCore, sets one price for every waiting
        request and then moves cash.
"""

from ethereum.ercs import IERC20

from hyper_vyper import constants
from hyper_vyper import conversions
from hyper_vyper import core_writer
from hyper_vyper import precompiles

implements: IERC20  # the compiler checks the share's ERC-20 ABI


interface SharePolicy:
    def allowed(account: address) -> bool: view


struct Pull:
    dex: uint32  # constants.SPOT_DEX for spot
    amount: uint256  # HyperEVM USDC


struct Plan:  # what settle would do now
    need: uint256  # the cash the redemptions due within PULL_AHEAD need, with PULL_MARGIN
    short: uint256  # the part of `need` that is not on HyperEVM
    pulls: DynArray[Pull, MAX_DEXES + 2]  # spot, DEX 0, then each listed HIP-3 DEX


# --- Units ---------------------------------------------------------------------
# USDC has 6 decimals and shares have 18. A price is USDC per share with 18
# decimals, so $1.00 is 10**18 and shares = assets * SCALE // price. SCALE is
# 10**30 because 6 + 30 - 18 = 18 share decimals. A position size in coins times a
# raw HyperCore mark price is USD with 6 decimals, the same unit as a value.
# The source checker allows only literal constants.
SCALE: constant(uint256) = 1_000_000_000_000_000_000_000_000_000_000  # 10**30
ONE_DOLLAR: constant(uint256) = 1_000_000_000_000_000_000  # 10**18
BPS: constant(uint256) = 10_000
CORE_PER_EVM_USDC: constant(uint256) = 100  # HyperCore USDC has 8 decimals = HyperEVM USDC (6) x 100

# --- Fixed rules ---------------------------------------------------------------
PERIOD: constant(uint256) = 3600  # seconds between settles
YEAR: constant(uint256) = 31_536_000  # seconds in the management fee's year
CUTOFF: constant(uint256) = 300  # a deposit request this close to a settle joins the next batch
SPREAD: constant(uint256) = 5  # bps on each side
WALK: constant(uint256) = 12  # redemption hours one settle fills, so a late settle catches up
PULL_MARGIN: constant(uint256) = 100  # bps extra on a pull, for price moves
PULL_AHEAD: constant(uint256) = 7_200  # seconds: settle pulls for the redemptions due this soon, two periods
PULL_BUFFER: constant(uint256) = 50  # bps a pull asks under its cap, leaving small headroom for a tick
CORE_RESERVE: constant(uint256) = 2_000_000  # USDC left on HyperCore for transfer gas and the first send's fee
MAX_DEXES: constant(uint256) = 8  # HIP-3 DEXes a vault can list (spot + DEX 0 + 8 fits HyperCore's 10-sendAsset/block limit)
AGENT_NAME: constant(String[5]) = "vault"  # fixed agent name: 90-day expiry, shown in extraAgents, revoked on replace
DEAD: constant(address) = 0x000000000000000000000000000000000000dEaD  # holds the seed shares
TIMELOCK_MARGIN: constant(uint256) = 604_800  # 7 days

# --- Hard limits for every vault -----------------------------------------------
MIN_REDEEM_WAIT: constant(uint256) = 86_400  # 1 day
MAX_REDEEM_WAIT: constant(uint256) = 2_592_000  # 30 days
MIN_SEED: constant(uint256) = 10_000_000  # 5 x CORE_RESERVE, see __init__
MAX_FEE: constant(uint256) = 5_000  # 50%
MAX_MANAGEMENT_FEE: constant(uint256) = 500  # 5% a year
MAX_PROTOCOL_FEE: constant(uint256) = 2_000  # 20% of the fee
LEVERAGE_LIMIT: constant(uint256) = 100_000  # 10x

# --- Ids for `setting` and `propose(id)` ---------------------------------------
FEE_ID: constant(uint8) = 0
DEPOSIT_LIMIT_ID: constant(uint8) = 1
PULL_LEVERAGE_ID: constant(uint8) = 2
MANAGEMENT_FEE_ID: constant(uint8) = 3
N_SETTINGS: constant(uint8) = 4
ADD_DEX: constant(uint8) = 4


struct Request:
    # A deposit's batch is a `deposit_batch` number, and each priced batch adds one.
    # A redemption's batch is a clock hour (timestamp // PERIOD), like `redeem_batch`.
    batch: uint256
    amount: uint256  # USDC for a deposit, shares for a redeem


struct Pending:
    new_value: uint256
    eta: uint256


# --- ERC-20, ERC-4626 and ERC-7540 events --------------------------------------------
event Transfer:
    sender: indexed(address)
    receiver: indexed(address)
    value: uint256

event Approval:
    owner: indexed(address)
    spender: indexed(address)
    value: uint256

event DepositRequest:
    controller: indexed(address)
    owner: indexed(address)
    requestId: indexed(uint256)
    sender: address
    assets: uint256

event RedeemRequest:
    controller: indexed(address)
    owner: indexed(address)
    requestId: indexed(uint256)
    sender: address
    shares: uint256

event Deposit:
    sender: indexed(address)
    owner: indexed(address)
    assets: uint256
    shares: uint256

event Withdraw:
    sender: indexed(address)
    receiver: indexed(address)
    owner: indexed(address)
    assets: uint256
    shares: uint256

event OperatorSet:
    controller: indexed(address)
    operator: indexed(address)
    approved: bool

# --- Vault events --------------------------------------------------------------------
event Settled:
    value: uint256  # after deposits and paid redemptions
    core_spot: uint256  # HyperCore spot USDC
    perp_value: int256  # DEX 0 and each listed HIP-3 DEX
    price: uint256  # after the fees, before the spread
    fee_shares: uint256  # the performance fee, the protocol's cut included
    management_shares: uint256  # the management fee, the protocol's cut included
    deposit_batch: uint256
    deposit_assets: uint256  # 0 when the batch waits
    redeem_batch: uint256  # the oldest batch not yet filled
    redeem_shares: uint256  # 0 when no redemption batch was filled
    asked: int256  # USDC pushed, or minus the USDC the pulls asked for

event DepositCancelled:
    controller: indexed(address)
    assets: uint256

event Proposed:
    id: uint8
    new_value: uint256
    eta: uint256

event Changed:
    id: uint8
    new_value: uint256

event Cancelled:
    id: uint8

event RoleChanged:
    role: String[16]  # `agent`, `pending owner` or `owner`
    account: indexed(address)

event GuardianSet:
    account: indexed(address)
    allowed: bool

event Stopped:  # deposits stop at every stop
    agent_cleared: bool  # `agent` is zero after the stop; confirm revocation on HyperCore via extraAgents or userRole
    reason: String[32]  # `guardian`, `dex` or `low price`

event Resumed:  # deposits restart
    pass

event Rekeyed:
    replacement: address  # zero when the replacement was already a HyperCore user; confirm on HyperCore via extraAgents or userRole


# --- Shares ------------------------------------------------------------------------
name: public(String[64])
symbol: public(String[32])
decimals: public(constant(uint8)) = 18
totalSupply: public(uint256)
balanceOf: public(HashMap[address, uint256])  # the vault's own holds unclaimed deposit shares and waiting redemption shares
allowance: public(HashMap[address, HashMap[address, uint256]])
isOperator: public(HashMap[address, HashMap[address, bool]])  # controller, then operator

asset: public(immutable(address))  # USDC
policy: public(immutable(address))  # zero for an open vault
redeem_wait: public(immutable(uint256))  # seconds from a redemption request to its due hour
timelock: public(immutable(uint256))  # seconds a change waits
mode: public(immutable(uint8))  # the HyperCore account mode: 1 standard (`disabled`), 2 unified (`unifiedAccount`)
protocol_fee: public(immutable(uint256))  # bps of each fee that goes to `protocol_recipient`
protocol_recipient: public(immutable(address))  # gets the protocol's cut of each fee
fee_recipient: public(immutable(address))  # gets the rest of the fee shares

# --- Roles -------------------------------------------------------------------------
owner: public(address)
pending_owner: public(address)  # named by `transfer_ownership`, until it accepts
guardian: public(HashMap[address, bool])
agent: public(address)  # zero from the deploy until the first install, and after each stop

# FEE_ID: bps of the gain above the high-water mark. DEPOSIT_LIMIT_ID: USDC.
# PULL_LEVERAGE_ID: bps, 30_000 = 3x, the redemption pull cap (it limits no trade).
# MANAGEMENT_FEE_ID: bps of the value per year.
setting: public(HashMap[uint8, uint256])  # each setting by id
pending: public(HashMap[uint8, Pending])  # the pending change of each id, with an `eta` of 0 when none waits
dexes: DynArray[uint32, MAX_DEXES]  # the listed HIP-3 DEXes, never dropped. The key may also trade on perp DEX 0
deposits_stopped: public(bool)  # while true, settle prices no deposits and a waiting deposit can cancel

# --- Requests ------------------------------------------------------------------------
deposit_batch: public(uint256)  # the batch the next settle prices
deposit_total: public(HashMap[uint256, uint256])  # the USDC of each deposit batch
deposit_price: public(HashMap[uint256, uint256])  # the price of each priced deposit batch, spread included
deposit_request: public(HashMap[address, Request])  # each controller's deposit request
waiting_deposits: public(uint256)  # USDC of every waiting deposit

redeem_batch: public(uint256)  # the oldest redemption hour with waiting shares, or an empty hour when none wait
redeem_total: public(HashMap[uint256, uint256])  # the shares of each redemption hour
next_hour: HashMap[uint256, uint256]  # from each hour with shares to the next one, and 0 from the newest
last_hour: uint256  # the newest hour with shares
redeem_price: public(HashMap[uint256, uint256])  # the price of each filled redemption hour, spread included
redeem_request: public(HashMap[address, Request])  # each controller's redemption request
waiting_redemptions: public(uint256)  # shares of every waiting redemption

unclaimed_redemptions: public(uint256)  # HyperEVM USDC of every unclaimed redemption

# --- Last settle ---------------------------------------------------------------------
last_settle: public(uint256)  # the timestamp of the last settle
last_value: public(uint256)  # USDC, after the last settle's deposits and paid redemptions
high_water_mark: public(uint256)  # per share, after the fees and scaled with each batch's spread


@deploy
def __init__(
    name_: String[64],
    symbol_: String[32],
    owner_: address,
    guardian_: address,
    fee_recipient_: address,
    policy_: address,
    protocol_fee_: uint256,
    protocol_recipient_: address,
    settings_: uint256[N_SETTINGS],
    dexes_: DynArray[uint32, MAX_DEXES],
    redeem_wait_: uint256,
    timelock_: uint256,
    mode_: uint8,
    seed: uint256,
):
    """
    @notice Store the roles, settings and DEXes, and mint the seed shares to a dead address,
        so the supply is never 0.
    @dev The factory deploys the vault and moves `seed` USDC into it in the same transaction,
        and each argument is as in its `create`. The vault starts with no agent, a
        `last_value` of `seed` and a high-water mark of $1.00. Reverts: `redeem wait`,
        `timelock`, `seed`, `mode`, `zero role`, `protocol fee`, `not allowed` if the fee
        recipient, or the protocol recipient with a fee above 0, is zero or the vault, a
        hard-limit revert, no text for a DEX that never existed, and `Unsupported chain` on
        a chain other than HyperEVM.
    """
    assert redeem_wait_ >= MIN_REDEEM_WAIT and redeem_wait_ <= MAX_REDEEM_WAIT, "redeem wait"
    assert timelock_ >= redeem_wait_ + TIMELOCK_MARGIN, "timelock"
    assert seed >= MIN_SEED, "seed"
    assert mode_ in [constants.ABSTRACTION_DISABLED, constants.ABSTRACTION_UNIFIED_ACCOUNT], "mode"
    assert owner_ != empty(address) and guardian_ != empty(address), "zero role"
    self.name = name_
    self.symbol = symbol_
    asset = conversions.usdc_address()
    policy = policy_
    redeem_wait = redeem_wait_
    timelock = timelock_
    mode = mode_
    protocol_fee = protocol_fee_
    protocol_recipient = protocol_recipient_
    assert protocol_fee <= MAX_PROTOCOL_FEE, "protocol fee"
    if protocol_fee > 0:
        self._check_receiver(protocol_recipient)
    self.owner = owner_
    log RoleChanged(role="owner", account=owner_)
    self.guardian[guardian_] = True
    log GuardianSet(account=guardian_, allowed=True)
    fee_recipient = fee_recipient_
    self._check_receiver(fee_recipient_)  # the fee is paid in shares
    for i: uint8 in range(N_SETTINGS):
        self._check_limit(i, settings_[i])
        self.setting[i] = settings_[i]
    for dex: uint32 in dexes_:
        self._check_limit(ADD_DEX, convert(dex, uint256))
        self.dexes.append(dex)
    self._move(empty(address), DEAD, seed * SCALE // ONE_DOLLAR)
    self.last_settle = block.timestamp
    self.redeem_batch = block.timestamp // PERIOD
    self.last_value = seed
    self.high_water_mark = ONE_DOLLAR


# =================================================================================
# Shares
# =================================================================================


@external
def transfer(receiver: address, amount: uint256) -> bool:
    """
    @notice Move shares. The share policy is not checked.
    @dev Reverts: `not allowed` if `receiver` is zero or the vault.
    """
    self._check_receiver(receiver)
    self._move(msg.sender, receiver, amount)
    return True


@external
def transferFrom(sender: address, receiver: address, amount: uint256) -> bool:
    """
    @notice Move shares with an allowance. An allowance of `max_value(uint256)` never decreases.
    @dev Reverts: `not allowed` if `receiver` is zero or the vault.
    """
    self._spend_allowance(sender, amount)
    self._check_receiver(receiver)
    self._move(sender, receiver, amount)
    return True


@external
def approve(spender: address, amount: uint256) -> bool:
    """
    @notice As ERC-20.
    """
    self.allowance[msg.sender][spender] = amount
    log Approval(owner=msg.sender, spender=spender, value=amount)
    return True


@external
def setOperator(operator: address, approved: bool) -> bool:
    """
    @notice Let `operator` request and claim for the caller, as ERC-7540.
    """
    self.isOperator[msg.sender][operator] = approved
    log OperatorSet(controller=msg.sender, operator=operator, approved=approved)
    return True


@external
@view
def share() -> address:
    """
    @notice The vault itself, as ERC-7575.
    """
    return self


@external
@view
def vault(asset_: address) -> address:
    """
    @notice The vault itself for `asset`, and zero for any other token, as ERC-7575.
    @param asset_ The asset address to look up
    @return The vault address, or zero for another asset
    """
    if asset_ == asset:
        return self
    return empty(address)


@external
@pure
def supportsInterface(interface_id: bytes4) -> bool:
    """
    @notice True for ERC-165 (`0x01ffc9a7`), ERC-7575 vault (`0x2f0a18c5`) and share
        (`0xf815c03d`), the ERC-7540 operator (`0xe3bc4e65`), async deposit (`0xce3bbe50`)
        and async redeem (`0x620ee8e4`).
    """
    return interface_id in [0x01ffc9a7, 0x2f0a18c5, 0xf815c03d, 0xe3bc4e65, 0xce3bbe50, 0x620ee8e4]


@internal
def _move(sender: address, receiver: address, amount: uint256):
    """Every share movement. As ERC-20 logs them, a mint comes from the zero address
    and a burn goes to that address. No holder can send to zero."""
    if sender == empty(address):
        self.totalSupply += amount
    else:
        self.balanceOf[sender] -= amount
    if receiver == empty(address):
        self.totalSupply -= amount
    else:
        self.balanceOf[receiver] += amount
    log Transfer(sender=sender, receiver=receiver, value=amount)


@internal
def _spend_allowance(owner: address, amount: uint256):
    if self.allowance[owner][msg.sender] != max_value(uint256):
        self.allowance[owner][msg.sender] -= amount


@internal
@view
def _check_policy(controller: address):
    """Only a request checks the policy, so a policy never holds money already asked for."""
    assert policy == empty(address) or staticcall SharePolicy(policy).allowed(controller), "not allowed"


@internal
@view
def _check_receiver(account: address):
    """Shares never go to zero, which would burn them, or to the vault, which holds
    the shares of waiting redemptions."""
    assert account not in [empty(address), self], "not allowed"


@internal
@view
def _check_controller(controller: address):
    """Only a controller or its operator can request for the controller, or claim with
    a choice of receiver or amount."""
    assert msg.sender == controller or self.isOperator[controller][msg.sender], "not operator"


# =================================================================================
# Value views
# =================================================================================


@internal
@view
def _cash() -> uint256:
    """HyperEVM USDC that belongs to the holders."""
    balance: uint256 = staticcall IERC20(asset).balanceOf(self)
    return balance - min(balance, self.waiting_deposits + self.unclaimed_redemptions)


@external
@view
def totalAssets() -> uint256:
    """
    @notice The value at the last settle.
    """
    return self.last_value


@external
@view
def convertToShares(assets: uint256) -> uint256:
    """
    @notice Shares for `assets` at the last settle, with no spread. Not a live price.
        Uses a 1 micro-USDC denominator floor when `last_value` is 0.
    """
    return assets * self.totalSupply // max(self.last_value, 1)


@external
@view
def convertToAssets(shares: uint256) -> uint256:
    """
    @notice USDC for `shares` at the last settle, with no spread. Unchanged until the
        next settle succeeds; lending markets check `last_settle()` for freshness.
    """
    return shares * self.last_value // self.totalSupply


@external
@view
def listed_dexes() -> DynArray[uint32, MAX_DEXES]:
    """
    @notice The listed HIP-3 DEXes. The key may also trade on perp DEX 0.
    """
    return self.dexes


# =================================================================================
# Requests
# =================================================================================
# A request puts USDC or shares into a batch that a settle prices. Each controller has one
# request per side, so every request id is 0 and the views ignore `request_id`. Only the
# controller or its operator requests for the controller, and a request first claims the
# controller's unclaimed deposit or redemption on its side.


@external
def requestDeposit(assets: uint256, controller: address, owner: address) -> uint256:
    """
    @notice Join the next deposit batch. The USDC waits in the vault, outside the value, until
        a settle prices the batch.
    @dev The batch is `deposit_batch`, or the one after it within `CUTOFF` of the next
        settle. Reverts: `not operator`, `not allowed` if the share policy refuses
        `controller`, `deposits stopped`, `zero assets`, `deposit limit` if `last_value`
        plus `waiting_deposits` plus `assets` is above `DEPOSIT_LIMIT`, and `wait for your
        batch` if the controller's deposit waits in another batch.
    @param assets USDC, 6 decimals
    @param controller The address that owns the request
    @param owner The address that pays. The caller must also be `owner` or its operator
    @return 0, the request id
    @custom:caller The controller or its operator
    """
    self._check_controller(owner)
    self._check_controller(controller)
    self._check_policy(controller)
    assert not self.deposits_stopped, "deposits stopped"
    assert assets > 0, "zero assets"
    assert self.last_value + self.waiting_deposits + assets <= self.setting[DEPOSIT_LIMIT_ID], "deposit limit"
    batch: uint256 = self.deposit_batch
    if block.timestamp + CUTOFF >= self.last_settle + PERIOD:
        batch += 1
    self._claim_all_deposit(controller)
    t: Request = self.deposit_request[controller]
    assert t.amount == 0 or t.batch == batch, "wait for your batch"
    assert extcall IERC20(asset).transferFrom(owner, self, assets, default_return_value=True)
    self.deposit_request[controller] = Request(batch=batch, amount=t.amount + assets)
    self.deposit_total[batch] += assets
    self.waiting_deposits += assets
    log DepositRequest(controller=controller, owner=owner, requestId=0, sender=msg.sender, assets=assets)
    return 0


@external
def requestRedeem(shares: uint256, controller: address, owner: address) -> uint256:
    """
    @notice Join the redemption batch of the first clock hour after `redeem_wait`. The shares
        stay in the vault until a settle fills the batch, and nobody can cancel.
    @dev The call also claims the owner's unclaimed deposit. Reverts: `not operator`, `not
        allowed` if the share policy refuses `controller`, `zero shares`, `wait for your
        batch`, no text if `owner` lacks the shares or allowance, and USDC's own error if it
        blocks a controller with an unclaimed redemption.
    @param controller The address that owns the request
    @param owner The holder. The caller is `owner` or its operator, or spends a share
        allowance from `owner`
    @return 0, the request id
    @custom:caller The controller or its operator
    """
    if msg.sender != owner and not self.isOperator[owner][msg.sender]:
        self._spend_allowance(owner, shares)
    self._check_controller(controller)
    self._check_policy(controller)
    assert shares > 0, "zero shares"
    hour: uint256 = (block.timestamp + redeem_wait) // PERIOD + 1
    if self.waiting_redemptions == 0:
        # No redemption waits, so settle starts at `hour`. redeem_batch never moves
        # back, because the wait puts `hour` after every hour that settle has filled.
        self.redeem_batch = hour
    elif self.redeem_total[hour] == 0:
        self.next_hour[self.last_hour] = hour  # hours only grow, so the list stays in order
    self.last_hour = hour
    self._claim_all_redeem(controller)
    self._claim_all_deposit(owner)
    t: Request = self.redeem_request[controller]
    assert t.amount == 0 or t.batch == hour, "wait for your batch"
    self._move(owner, self, shares)
    self.redeem_request[controller] = Request(batch=hour, amount=t.amount + shares)
    self.redeem_total[hour] += shares
    self.waiting_redemptions += shares
    log RedeemRequest(controller=controller, owner=owner, requestId=0, sender=msg.sender, shares=shares)
    return 0


@external
def cancel_deposit(receiver: address, controller: address):
    """
    @notice Send the controller's waiting deposit back to `receiver` while deposits are stopped.
    @dev Reverts: `not operator`, `deposits open`, `nothing waiting`.
    @custom:caller The controller or its operator
    """
    self._check_controller(controller)
    assert self.deposits_stopped, "deposits open"
    t: Request = self.deposit_request[controller]
    assert t.amount > 0 and t.batch >= self.deposit_batch, "nothing waiting"
    self.deposit_request[controller] = empty(Request)
    self.deposit_total[t.batch] -= t.amount
    self.waiting_deposits -= t.amount
    assert extcall IERC20(asset).transfer(receiver, t.amount, default_return_value=True)
    log DepositCancelled(controller=controller, assets=t.amount)


@internal
@view
def _settled(t: Request, settled_below: uint256) -> uint256:
    if t.batch < settled_below:
        return t.amount
    return 0


@external
@view
def pendingDepositRequest(request_id: uint256, controller: address) -> uint256:
    """
    @notice The USDC of the controller's waiting deposit.
    """
    t: Request = self.deposit_request[controller]
    return t.amount - self._settled(t, self.deposit_batch)


@external
@view
def claimableDepositRequest(request_id: uint256, controller: address) -> uint256:
    """
    @notice The USDC of the controller's unclaimed deposit.
    """
    return self._settled(self.deposit_request[controller], self.deposit_batch)


@external
@view
def pendingRedeemRequest(request_id: uint256, controller: address) -> uint256:
    """
    @notice The shares of the controller's waiting redemption.
    """
    t: Request = self.redeem_request[controller]
    return t.amount - self._settled(t, self.redeem_batch)


@external
@view
def claimableRedeemRequest(request_id: uint256, controller: address) -> uint256:
    """
    @notice The shares of the controller's unclaimed redemption.
    """
    return self._settled(self.redeem_request[controller], self.redeem_batch)


# =================================================================================
# Claims
# =================================================================================
# A request is unclaimed once settle moves past its batch. A claim never checks the share
# policy. Every claim but `claim` reverts with `not operator`, then with `nothing to claim`
# when the controller has nothing unclaimed. A claim of part leaves the rest unclaimed, a
# claim of 0 on an unclaimed request moves nothing, and a claim above the unclaimed amount
# reverts with no text. `deposit` and `mint` also revert with `not allowed` if the receiver
# is zero or the vault. The vault has no `preview*` functions, as ERC-7540 requires for
# async requests.


@internal
@view
def _claimable_deposit_price(controller: address) -> uint256:
    """The price for a claim that picks the receiver or the amount."""
    self._check_controller(controller)
    t: Request = self.deposit_request[controller]
    assert t.amount > 0 and t.batch < self.deposit_batch, "nothing to claim"
    return self.deposit_price[t.batch]


@internal
@view
def _claimable_redeem_price(controller: address) -> uint256:
    self._check_controller(controller)
    t: Request = self.redeem_request[controller]
    assert t.amount > 0 and t.batch < self.redeem_batch, "nothing to claim"
    return self.redeem_price[t.batch]


@internal
def _claim_deposit(assets: uint256, shares: uint256, receiver: address, controller: address):
    """Spend `assets` of the unclaimed deposit for `shares`. A claim above the
    unclaimed amount underflows."""
    if receiver != controller:
        self._check_receiver(receiver)
    self.deposit_request[controller].amount -= assets
    self._move(self, receiver, shares)
    log Deposit(sender=controller, owner=receiver, assets=assets, shares=shares)


@internal
def _claim_redeem(shares: uint256, assets: uint256, receiver: address, controller: address):
    self.redeem_request[controller].amount -= shares
    self.unclaimed_redemptions -= assets
    assert extcall IERC20(asset).transfer(receiver, assets, default_return_value=True)
    log Withdraw(sender=msg.sender, receiver=receiver, owner=controller, assets=assets, shares=shares)


@internal
def _claim_all_deposit(controller: address) -> bool:
    """Claim all of the unclaimed deposit into the controller."""
    t: Request = self.deposit_request[controller]
    assets: uint256 = self._settled(t, self.deposit_batch)
    if assets > 0:
        self._claim_deposit(assets, assets * SCALE // self.deposit_price[t.batch], controller, controller)
    return assets > 0


@internal
def _claim_all_redeem(controller: address) -> bool:
    """Claim all of the unclaimed redemption into the controller."""
    t: Request = self.redeem_request[controller]
    shares: uint256 = self._settled(t, self.redeem_batch)
    if shares > 0:
        self._claim_redeem(shares, shares * self.redeem_price[t.batch] // SCALE, controller, controller)
    return shares > 0


@external
def claim(controller: address):
    """
    @notice Pay the controller's unclaimed deposit and unclaimed redemption into the controller
        itself, so a keeper can claim for everyone.
    @dev Reverts: `nothing to claim` if neither side has anything unclaimed.
    @custom:caller Anyone
    """
    deposit_claimed: bool = self._claim_all_deposit(controller)
    redeem_claimed: bool = self._claim_all_redeem(controller)
    assert deposit_claimed or redeem_claimed, "nothing to claim"


@external
def deposit(assets: uint256, receiver: address, controller: address = msg.sender) -> uint256:
    """
    @notice Claim the shares of a deposit, by USDC.
    @param assets The USDC of the unclaimed deposit to spend
    @param controller The caller, if omitted
    @return The shares, rounded down
    @custom:caller The controller or its operator
    """
    shares: uint256 = assets * SCALE // self._claimable_deposit_price(controller)
    self._claim_deposit(assets, shares, receiver, controller)
    return shares


@external
def mint(shares: uint256, receiver: address, controller: address = msg.sender) -> uint256:
    """
    @notice Claim the shares of a deposit, by shares.
    @param controller The caller, if omitted
    @return The USDC spent, rounded up
    @custom:caller The controller or its operator
    """
    assets: uint256 = (shares * self._claimable_deposit_price(controller) + SCALE - 1) // SCALE
    self._claim_deposit(assets, shares, receiver, controller)
    return assets


@external
def redeem(shares: uint256, receiver: address, controller: address) -> uint256:
    """
    @notice Claim the USDC of a redemption, by shares. Works while deposits or trading are
        stopped, unless USDC pauses or blocks the transfer.
    @return The USDC, rounded down
    @custom:caller The controller or its operator
    """
    assets: uint256 = shares * self._claimable_redeem_price(controller) // SCALE
    self._claim_redeem(shares, assets, receiver, controller)
    return assets


@external
def withdraw(assets: uint256, receiver: address, controller: address) -> uint256:
    """
    @notice Claim the USDC of a redemption, by USDC. Works while deposits or trading are
        stopped, unless USDC pauses or blocks the transfer.
    @return The shares spent, rounded up
    @custom:caller The controller or its operator
    """
    price: uint256 = self._claimable_redeem_price(controller)
    shares: uint256 = (assets * SCALE + price - 1) // price
    self._claim_redeem(shares, assets, receiver, controller)
    return shares


@external
@view
def maxDeposit(controller: address) -> uint256:
    """
    @notice The USDC of the controller's unclaimed deposit.
    """
    return self._settled(self.deposit_request[controller], self.deposit_batch)


@external
@view
def maxMint(controller: address) -> uint256:
    """
    @notice The shares of the controller's unclaimed deposit, at the batch price.
    """
    t: Request = self.deposit_request[controller]
    return self._settled(t, self.deposit_batch) * SCALE // max(self.deposit_price[t.batch], 1)


@external
@view
def maxRedeem(controller: address) -> uint256:
    """
    @notice The shares of the controller's unclaimed redemption.
    """
    return self._settled(self.redeem_request[controller], self.redeem_batch)


@external
@view
def maxWithdraw(controller: address) -> uint256:
    """
    @notice The USDC of the controller's unclaimed redemption, at the batch price.
    """
    t: Request = self.redeem_request[controller]
    return self._settled(t, self.redeem_batch) * self.redeem_price[t.batch] // SCALE


# =================================================================================
# Settle
# =================================================================================


@external
def settle():
    """
    @notice Value the vault, take the fees, price the deposit batch, fill each due redemption
        batch whose cash is on HyperEVM, and move cash.
    @dev
        1. Value. The HyperEVM cash, HyperCore spot USDC, and the account value on perp DEX 0
           and each listed HIP-3 DEX, stopped at 0. In standard mode a HIP-3 value below 0
           reads as 0, and without a HyperCore account the HyperCore parts read 0.
        2. Fees. The management fee for the seconds since the last settle (capped at `YEAR` per
           settle), on the lower of the value then and now, then the performance fee above the
           high-water mark. Each mints shares worth the fee, and the protocol's cut comes out of
           them. The management fee stops an hour after a redemption falls due unpaid.
        3. Deposits. A post-fee price below `BPS // SPREAD` stops deposits with reason `low price`.
           Otherwise price the deposit batch at the price plus `SPREAD`, unless deposits are stopped.
        4. Redemptions. Fill each due batch, oldest first and at most `WALK`, at the price
           less `SPREAD`, while its USDC is on HyperEVM. When the post-fill price `after`
           exceeds `price`, the high-water mark scales proportionally (`ceil(hwm * after / price)`),
           or saturates at `max_value(uint256)` if `hwm * after` would overflow.
        5. Cash. Only with a HyperCore account, set the account mode; when the redemption price
           is above 0, pull what the redemptions due within `PULL_AHEAD` lack (from spot only in
           unified mode, and skipped when a zero USDC self-transfer fails), or push the surplus
           to perp DEX 0. A refused pull or push moves nothing.

        Reverts: `too early` within `PERIOD` of the last settle, no text when a HyperCore read
        fails, and USDC's own error when its balance read fails.
    @custom:caller Anyone, once an hour
    """
    assert block.timestamp >= self.last_settle + PERIOD, "too early"
    end: uint256 = block.timestamp
    if self._late():
        end = (self.redeem_batch + 1) * PERIOD
    elapsed: uint256 = min(end - min(end, self.last_settle), YEAR)
    self.last_settle = block.timestamp
    active: bool = precompiles.core_user_exists(self)
    # CoreWriter actions run after the EVM block, so these reads hold for the whole settle.
    b: precompiles.SpotBalance = empty(precompiles.SpotBalance)
    sums: DynArray[precompiles.AccountMarginSummary, MAX_DEXES + 1] = []  # DEX 0, then each listed HIP-3 DEX
    dex0_withdrawable: uint256 = 0  # what HyperCore lets leave perp DEX 0
    perp: int256 = 0  # DEX 0's account value can be negative
    if active:
        b = precompiles.spot_balance(self, constants.USDC_TOKEN_INDEX)
        sums, dex0_withdrawable = self._read_dexes()
        for h: precompiles.AccountMarginSummary in sums:
            perp += convert(h.account_value, int256)
    spot: uint256 = convert(b.total, uint256) // CORE_PER_EVM_USDC
    value: uint256 = convert(max(convert(self._cash() + spot, int256) + perp, 0), uint256)
    price: uint256 = value * SCALE // self.totalSupply

    management_shares: uint256 = 0
    fee: uint256 = min(value, self.last_value) * self.setting[MANAGEMENT_FEE_ID] * elapsed // (BPS * YEAR)
    if fee > 0:
        management_shares = self._mint_fee(fee, value)
        price = value * SCALE // self.totalSupply
    fee_shares: uint256 = 0
    if price > self.high_water_mark:
        fee = (price - self.high_water_mark) * self.totalSupply // SCALE * self.setting[FEE_ID] // BPS
        fee_shares = self._mint_fee(fee, value)
        price = value * SCALE // self.totalSupply
        self.high_water_mark = price

    if price < BPS // SPREAD and not self.deposits_stopped:
        self._stop_deposits("low price")  # below the smallest price where SPREAD adds a unit

    d_batch: uint256 = self.deposit_batch
    d_assets: uint256 = self._fill_deposits(price)
    value += d_assets
    r_price: uint256 = price * (BPS - SPREAD) // BPS
    r_shares: uint256 = 0
    value, r_shares = self._fill_redemptions(r_price, value)

    # Spread lifts the share price from price to after. Scale high_water_mark by the
    # same ratio (rounded up) so spread never triggers a fee or shrinks the loss left
    # to recover. Nothing fills at price 0, so after > price means price >= 1 and hwm * after >= 1.
    after: uint256 = value * SCALE // self.totalSupply
    if after > price:
        hwm: uint256 = self.high_water_mark
        if hwm > max_value(uint256) // after:
            self.high_water_mark = max_value(uint256)
        else:
            self.high_water_mark = (hwm * after - 1) // price + 1

    asked: int256 = 0
    if active:
        # Sets the account mode once, and a later call changes nothing.
        core_writer.set_abstraction(self, mode)
        if r_price > 0:
            cash: uint256 = self._cash()
            asked = self._move_cash(self._plan(sums, dex0_withdrawable, b, r_price, cash), cash)

    self.last_value = value
    log Settled(
        value=value,
        core_spot=spot,
        perp_value=perp,
        price=price,
        fee_shares=fee_shares,
        management_shares=management_shares,
        deposit_batch=d_batch,
        deposit_assets=d_assets,
        redeem_batch=self.redeem_batch,
        redeem_shares=r_shares,
        asked=asked,
    )


@internal
@view
def _late() -> bool:
    """The oldest waiting redemption fell due more than an hour ago."""
    return self.redeem_total[self.redeem_batch] > 0 and (self.redeem_batch + 1) * PERIOD <= block.timestamp


@internal
def _mint_fee(fee: uint256, value_: uint256) -> uint256:
    """Mint shares worth `fee` USDC at `value_`, and return them. The protocol's cut
    comes out of these shares."""
    shares: uint256 = fee * self.totalSupply // (value_ - fee)
    protocol_shares: uint256 = shares * protocol_fee // BPS
    if protocol_shares > 0:
        self._move(empty(address), protocol_recipient, protocol_shares)
    self._move(empty(address), fee_recipient, shares - protocol_shares)
    return shares


@internal
def _fill_deposits(price: uint256) -> uint256:
    """Price the whole deposit batch at one price and return its USDC. While
    deposits are stopped, the batch waits."""
    if self.deposits_stopped:
        return 0
    batch: uint256 = self.deposit_batch
    assets: uint256 = self.deposit_total[batch]
    self.deposit_batch = batch + 1
    if assets == 0:
        return 0
    d_price: uint256 = price * (BPS + SPREAD) // BPS
    self.deposit_price[batch] = d_price
    self.waiting_deposits -= assets
    self._move(empty(address), self, assets * SCALE // d_price)
    return assets


@internal
def _fill_redemptions(r_price: uint256, value_: uint256) -> (uint256, uint256):
    """Fill each due redemption batch at one price, oldest first, while its cash is on
    HyperEVM. Return the value after the paid redemptions, and the shares filled."""
    left: uint256 = value_
    filled: uint256 = 0
    for i: uint256 in range(WALK):
        hour: uint256 = self.redeem_batch
        shares: uint256 = self.redeem_total[hour]
        paid: uint256 = shares * r_price // SCALE
        if shares == 0 or hour * PERIOD > block.timestamp or paid > self._cash() or r_price == 0:
            break
        self.redeem_price[hour] = r_price
        self.waiting_redemptions -= shares
        self.unclaimed_redemptions += paid
        self._move(self, empty(address), shares)
        left -= min(paid, left)
        filled += shares
        # The next hour with shares. After the newest, one hour on, so a claim sees this hour as filled.
        self.redeem_batch = max(self.next_hour[hour], hour + 1)
    return left, filled


@internal
def _move_cash(p: Plan, cash: uint256) -> int256:
    """Pull what the redemptions due soon lack, or push the surplus to the perp account.
    Return the USDC pushed, or minus the USDC the pulls asked for."""
    asked: int256 = 0
    if p.short > 0:
        # Skip pulls while USDC is paused or blocks the vault, so HyperCore never debits a credit that reverts.
        ok: bool = False
        out: Bytes[32] = b""
        ok, out = raw_call(
            asset,
            abi_encode(self, empty(uint256), method_id=method_id("transfer(address,uint256)")),
            max_outsize=32,
            revert_on_failure=False,
        )
        if ok and (len(out) == 0 or convert(out, bool)):
            # Each pull lands on the vault's HyperEVM address in the next block. HyperCore
            # refuses a pull above what it lets leave, and then nothing moves.
            for pull: Pull in p.pulls:
                if pull.amount > 0:
                    core_writer.send_asset(
                        constants.BASE_SYSTEM_ADDRESS, empty(address), pull.dex, constants.SPOT_DEX,
                        constants.USDC_TOKEN_INDEX, convert(pull.amount * CORE_PER_EVM_USDC, uint64),
                    )
                    asked -= convert(pull.amount, int256)
    elif cash * BPS > p.need * (BPS + PULL_MARGIN):  # a price wobble moves no cash
        # Through Circle's CoreDepositWallet. If Circle or a paused USDC refuses the
        # push, nothing moves and the approval goes back to 0.
        push: uint256 = cash - p.need
        wallet: address = conversions.core_deposit_wallet()
        pushed: bool = self._approve(wallet, push)
        if pushed:
            pushed = raw_call(wallet, abi_encode(push, constants.DEFAULT_PERP_DEX, method_id=method_id("deposit(uint256,uint32)")), revert_on_failure=False)
        if pushed:
            asked = convert(push, int256)
        else:
            self._approve(wallet, 0)
    return asked


@internal
def _approve(spender: address, amount: uint256) -> bool:
    """A USDC approval that returns false instead of reverting, for a paused token."""
    return raw_call(asset, abi_encode(spender, amount, method_id=method_id("approve(address,uint256)")), revert_on_failure=False)


@external
@view
def plan() -> Plan:
    """
    @notice Pre-settle estimate at the last price less the spread (before the next settle's
        fees, deposit fills and redemption fills): the cash the redemptions due soon need,
        the part that is short, and each pull (empty before the vault has a HyperCore account).
    @dev Each pull asks `PULL_BUFFER` under its cap.
    """
    sums: DynArray[precompiles.AccountMarginSummary, MAX_DEXES + 1] = []
    dex0_withdrawable: uint256 = 0
    b: precompiles.SpotBalance = empty(precompiles.SpotBalance)
    if precompiles.core_user_exists(self):
        sums, dex0_withdrawable = self._read_dexes()
        b = precompiles.spot_balance(self, constants.USDC_TOKEN_INDEX)
    price: uint256 = self.last_value * SCALE // self.totalSupply
    return self._plan(sums, dex0_withdrawable, b, price * (BPS - SPREAD) // BPS, self._cash())


@internal
@view
def _plan(
    sums: DynArray[precompiles.AccountMarginSummary, MAX_DEXES + 1],
    dex0_withdrawable: uint256,
    b: precompiles.SpotBalance,
    r_price: uint256,
    cash: uint256,
) -> Plan:
    """The pulls for the redemptions due within PULL_AHEAD, at most WALK hours of them,
    oldest first. Each pull asks PULL_BUFFER under its cap."""
    soon: uint256 = 0
    hour: uint256 = self.redeem_batch
    for i: uint256 in range(WALK):
        if hour * PERIOD > block.timestamp + PULL_AHEAD:
            break
        soon += self.redeem_total[hour]
        hour = self.next_hour[hour]  # 0 after the newest hour, and hour 0 holds no shares
    # Round the margin up, so a redemption under $0.0001 still gets one.
    need: uint256 = (soon * r_price // SCALE * (BPS + PULL_MARGIN) + BPS - 1) // BPS
    short: uint256 = need - min(need, cash)
    if len(sums) == 0:
        return Plan(need=need, short=short, pulls=[])
    caps: DynArray[Pull, MAX_DEXES + 2] = self._caps(sums, dex0_withdrawable, b)
    pulls: DynArray[Pull, MAX_DEXES + 2] = []
    left: uint256 = short
    for c: Pull in caps:
        step: uint256 = min(left, c.amount - c.amount * PULL_BUFFER // BPS)
        pulls.append(Pull(dex=c.dex, amount=step))
        left -= step
    return Plan(need=need, short=short, pulls=pulls)


@internal
@view
def _read_dexes() -> (DynArray[precompiles.AccountMarginSummary, MAX_DEXES + 1], uint256):
    """The perp account on DEX 0, then on each listed HIP-3 DEX, and DEX 0's
    `withdrawable` (0 in unified mode, where only spot pays). In standard mode a
    HIP-3 account value below 0 reads as 0."""
    sums: DynArray[precompiles.AccountMarginSummary, MAX_DEXES + 1] = [
        precompiles.account_margin_summary(constants.DEFAULT_PERP_DEX, self)
    ]
    for dex: uint32 in self.dexes:
        h: precompiles.AccountMarginSummary = precompiles.account_margin_summary(dex, self)
        if mode == constants.ABSTRACTION_DISABLED:
            h.account_value = max(h.account_value, 0)
        sums.append(h)
    w: uint256 = 0
    if mode == constants.ABSTRACTION_DISABLED:
        w = convert(precompiles.withdrawable(self), uint256)
    return sums, w


@internal
@view
def _caps(
    sums: DynArray[precompiles.AccountMarginSummary, MAX_DEXES + 1], dex0_withdrawable: uint256, b: precompiles.SpotBalance
) -> DynArray[Pull, MAX_DEXES + 2]:
    """The pull cap of spot, then of each perp DEX. A DEX's cap is the smaller of what
    HyperCore lets leave and the account value less `keep`, the margin that holds the
    DEX at PULL_LEVERAGE. DEX 0 also keeps CORE_RESERVE. Spot keeps CORE_RESERVE and
    what each DEX lacks of its `keep`, a deficit included, and the next DEXes keep what
    spot cannot, in pull order. In unified mode `keep` is at least the margin used, and
    each perp DEX cap is 0 because HyperCore refuses every perp DEX pull."""
    spot_free: uint256 = convert(b.total - min(b.hold, b.total), uint256) // CORE_PER_EVM_USDC  # a strange read never reverts settle
    caps: DynArray[Pull, MAX_DEXES + 2] = [Pull(dex=constants.SPOT_DEX, amount=spot_free - min(CORE_RESERVE, spot_free))]
    lack: uint256 = 0  # the margin the DEXes lack, with each deficit
    pull_leverage: uint256 = self.setting[PULL_LEVERAGE_ID]
    for i: uint256 in range(len(sums), bound=MAX_DEXES + 1):
        value: int256 = convert(sums[i].account_value, int256)
        worth: uint256 = convert(max(value, 0), uint256)
        ntl: uint256 = convert(sums[i].ntl_pos, uint256)
        free: uint256 = worth - min(convert(sums[i].margin_used, uint256), worth)
        dex: uint32 = constants.DEFAULT_PERP_DEX
        if i == 0:
            free = dex0_withdrawable - min(CORE_RESERVE, dex0_withdrawable)
        else:
            dex = self.dexes[i - 1]
        keep: uint256 = (ntl * BPS + pull_leverage - 1) // pull_leverage
        # In unified mode HyperCore may move spot onto a DEX worth less than its margin used,
        # and HyperCore refuses every pull from a perp DEX.
        if mode == constants.ABSTRACTION_UNIFIED_ACCOUNT:
            keep = max(keep, convert(sums[i].margin_used, uint256))
            free = 0
        lack += convert(max(convert(keep, int256) - value, 0), uint256)
        caps.append(Pull(dex=dex, amount=min(free, worth - min(keep, worth))))
    for i: uint256 in range(len(caps), bound=MAX_DEXES + 2):  # spot keeps the lack first, then each DEX in pull order
        kept: uint256 = min(lack, caps[i].amount)
        caps[i].amount -= kept
        lack -= kept
    return caps


# =================================================================================
# Agent key
# =================================================================================
# The OMS trades with an agent key on the vault's HyperCore account. A new vault has no
# agent, because a vault with no HyperCore account cannot add one, and deposits, settle
# and redemptions need none. `agent` is zero until the owner installs the first key with
# `approve_agent`, and after each stop.


@external
def check_dex(dex: uint32):
    """
    @notice Stop deposits while the vault holds a position on an unlisted perp DEX, where the
        value cannot see it. The key keeps trading.
    @dev The check keeps no record, so it fires again after a `resume` while the position is
        open. Reverts: `listed DEX`, `no position`, `already stopped`.
    @custom:caller Anyone
    """
    assert not self._listed(dex), "listed DEX"
    assert precompiles.account_margin_summary(dex, self).ntl_pos > 0, "no position"
    self._stop_deposits("dex")


@internal
@view
def _listed(dex: uint32) -> bool:
    return dex == constants.DEFAULT_PERP_DEX or dex in self.dexes


@internal
def _stop_deposits(reason: String[32]):
    """Stop deposits. The key keeps trading."""
    assert not self.deposits_stopped, "already stopped"
    self.deposits_stopped = True
    log Stopped(agent_cleared=self.agent == empty(address), reason=reason)


# =================================================================================
# Guardians and owner
# =================================================================================
# The owner can call every guardian function.


@internal
@view
def _only_owner():
    assert msg.sender == self.owner, "owner"


@internal
@view
def _only_guardian_or_owner():
    assert self.guardian[msg.sender] or msg.sender == self.owner, "guardian"


@external
def stop(salt: bytes32):
    """
    @notice Stop trading and deposits immediately.
    @dev The stop sets `agent` to zero. With a HyperCore account it installs a replacement
        agent under the fixed name `"vault"` at `keccak256(abi_encode(vault, salt, blockhash(block.number - 1)))`,
        an address that nobody holds a key for. A new `"vault"` agent revokes the one before it
        ([Hyperliquid](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/nonces-and-api-wallets)). If that address is
        already a HyperCore user, the stop installs nothing and `Rekeyed` logs zero, and a
        guardian calls `stop` again with a new salt. HyperCore also silently refuses an address
        that another account claimed as its own agent, even when `Rekeyed` logs nonzero, so
        confirm revocation off-chain via `extraAgents` or `userRole`. Resting orders and TWAPs
        from the old key stay open until a new key cancels them. Reverts: `guardian`.
    @param salt 32 random bytes
    @custom:caller A guardian or the owner
    """
    self._only_guardian_or_owner()
    self.deposits_stopped = True
    self.agent = empty(address)
    if precompiles.core_user_exists(self):
        replacement: address = convert(convert(keccak256(abi_encode(self, salt, blockhash(block.number - 1))), uint256) % 2**160, address)
        if precompiles.core_user_exists(replacement):
            replacement = empty(address)  # HyperCore would silently refuse it
        else:
            core_writer.add_api_wallet(replacement, AGENT_NAME)
        log Rekeyed(replacement=replacement)
    log Stopped(agent_cleared=True, reason="guardian")


@external
def resume():
    """
    @notice Reopen deposits. Trading restarts only with a new key.
    @dev A waiting deposit can cancel until this call, so the call has the cutoff of a new
        request. Reverts: `owner`, `cutoff`.
    @custom:caller The owner
    """
    self._only_owner()
    assert block.timestamp + CUTOFF < self.last_settle + PERIOD, "cutoff"
    self.deposits_stopped = False
    log Resumed()


@external
def approve_agent(agent: address):
    """
    @notice Set the account mode and install a new agent under the name `"vault"`, replacing
        the old one on HyperCore immediately. No timelock.
    @dev Queues `set_abstraction` before `add_api_wallet`, so a fresh account enters its target
        mode before the new key trades. HyperCore drops `"vault"` 90 days after its install and
        lists it in `extraAgents`, so the owner installs a new key every 60 days. HyperCore
        silently refuses an address that another account already named as its own agent, so
        confirm both the account mode and `extraAgents` or `userRole` before trading. Reverts:
        `owner`, `agent is a HyperCore user` for a zero agent or one that is already a user,
        because HyperCore would refuse it and leave the old key trading, and `not active`
        before the vault has a HyperCore account.
    @custom:caller The owner
    """
    self._only_owner()
    assert agent != empty(address) and not precompiles.core_user_exists(agent), "agent is a HyperCore user"
    assert precompiles.core_user_exists(self), "not active"
    self.agent = agent
    core_writer.set_abstraction(self, mode)
    core_writer.add_api_wallet(agent, AGENT_NAME)
    log RoleChanged(role="agent", account=agent)


@external
def set_guardian(account: address, allowed: bool):
    """
    @notice Add or remove a guardian immediately. The owner may also be one.
    @dev Reverts: `owner`.
    @custom:caller The owner
    """
    self._only_owner()
    self.guardian[account] = allowed
    log GuardianSet(account=account, allowed=allowed)


@external
def propose(id: uint8, new_value: uint256):
    """
    @notice Change a setting or list a DEX. A change that lowers or keeps a setting, or changes
        the deposit limit, starts immediately. Nobody can ever raise a fee. Every other change
        waits for the timelock.
    @dev A change that starts immediately also cancels a waiting change of the same id, so an
        older raise cannot start later. Reverts: `owner`, `unknown setting`, `fee never
        increases`, a hard-limit revert.
    @param id 0 fee, 1 deposit limit, 2 pull leverage, 3 management fee, 4 a new DEX
    @custom:caller The owner
    """
    self._only_owner()
    assert id <= ADD_DEX, "unknown setting"
    self._check_limit(id, new_value)
    if self._is_instant(id, new_value):
        if self.pending[id].eta != 0:
            self.pending[id] = empty(Pending)
            log Cancelled(id=id)
        self._apply(id, new_value)
        return
    assert id not in [FEE_ID, MANAGEMENT_FEE_ID], "fee never increases"
    eta: uint256 = block.timestamp + timelock
    self.pending[id] = Pending(new_value=new_value, eta=eta)
    log Proposed(id=id, new_value=new_value, eta=eta)


@external
def execute(id: uint8):
    """
    @notice Apply a pending change, from its `eta` until `redeem_wait` after it. Checks the
        hard limits again.
    @dev A late redemption does not hold it back. An expired change stays until the owner
        proposes again, or a guardian or the owner cancels it. Reverts: `not ready`,
        `expired`, a hard-limit revert.
    @custom:caller Anyone
    """
    p: Pending = self.pending[id]
    assert p.eta != 0 and block.timestamp >= p.eta, "not ready"
    assert block.timestamp <= p.eta + redeem_wait, "expired"
    self.pending[id] = empty(Pending)
    self._check_limit(id, p.new_value)
    self._apply(id, p.new_value)


@external
def cancel(id: uint8):
    """
    @notice Cancel a pending change.
    @dev Reverts: `guardian`, `not pending`.
    @custom:caller A guardian or the owner
    """
    self._only_guardian_or_owner()
    assert self.pending[id].eta != 0, "not pending"
    self.pending[id] = empty(Pending)
    log Cancelled(id=id)


@internal
@view
def _is_instant(id: uint8, new_value: uint256) -> bool:
    """Lowering or keeping a setting, or any deposit limit, starts immediately."""
    return id == DEPOSIT_LIMIT_ID or (id < N_SETTINGS and new_value <= self.setting[id])


@internal
@view
def _check_limit(id: uint8, new_value: uint256):
    """The hard limits that hold for every vault."""
    if id == FEE_ID:
        assert new_value <= MAX_FEE, "fee above 50%"
    elif id == MANAGEMENT_FEE_ID:
        assert new_value <= MAX_MANAGEMENT_FEE, "fee above 5%"
    elif id == PULL_LEVERAGE_ID:
        assert new_value >= BPS and new_value <= LEVERAGE_LIMIT, "leverage 1x to 10x"
    elif id == ADD_DEX:
        dex: uint32 = convert(new_value, uint32)
        assert not self._listed(dex), "listed DEX"
        assert len(self.dexes) < MAX_DEXES, "too many DEXes"
        # Reverts for a DEX that never existed, so a listed DEX never blocks settle.
        precompiles.account_margin_summary(dex, self)


@internal
def _apply(id: uint8, new_value: uint256):
    if id < N_SETTINGS:
        self.setting[id] = new_value
    else:
        self.dexes.append(convert(new_value, uint32))
    log Changed(id=id, new_value=new_value)


@external
def transfer_ownership(new_owner: address):
    """
    @notice Name the next owner, who must accept.
    @dev Reverts: `owner`.
    @custom:caller The owner
    """
    self._only_owner()
    self.pending_owner = new_owner
    log RoleChanged(role="pending owner", account=new_owner)


@external
def accept_ownership():
    """
    @notice Take over as owner.
    @dev Reverts: `pending owner`.
    @custom:caller The named owner
    """
    assert msg.sender == self.pending_owner, "pending owner"
    self.owner = msg.sender
    self.pending_owner = empty(address)
    log RoleChanged(role="owner", account=msg.sender)

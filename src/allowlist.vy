# pragma version 0.4.3
# SPDX-License-Identifier: AGPL-3.0-only
# pragma evm-version cancun
# pragma optimize codesize
# pragma nonreentrancy on
"""
@title Allowlist share policy
@notice The wallets that may request a deposit or a redemption in a KYC vault. An adder
        adds a wallet after it passes KYC. Only the owner, a Safe, removes a wallet or
        names an adder, so a stolen adder key cannot block a redemption request. A wallet
        that the owner removed stays off the list until the owner adds it again.
"""

owner: public(immutable(address))  # the Safe that removes wallets and names adders
allowed: public(HashMap[address, bool])  # on the list. The vault calls it
adder: public(HashMap[address, bool])  # can add wallets
removed: public(HashMap[address, bool])  # removed by the owner and not added again

event AllowedSet:
    account: indexed(address)
    allowed: bool

event AdderSet:
    account: indexed(address)
    allowed: bool


@deploy
def __init__(owner_: address):
    """
    @notice Fix the owner for good. A new owner means a new allowlist and new vaults.
    @dev Reverts: `zero owner`.
    """
    assert owner_ != empty(address), "zero owner"
    owner = owner_


@external
def add(account: address):
    """
    @notice Allow a wallet that passed KYC.
    @dev Only the owner adds back a wallet that the owner removed. Reverts: `adder`, `removed`.
    @custom:caller An adder or the owner
    """
    assert self.adder[msg.sender] or msg.sender == owner, "adder"
    assert msg.sender == owner or not self.removed[account], "removed"
    self.allowed[account] = True
    self.removed[account] = False
    log AllowedSet(account=account, allowed=True)


@external
def remove(account: address):
    """
    @notice Refuse the wallet's next request. Requests it already made still settle and pay.
    @dev Reverts: `owner`.
    @custom:caller The owner
    """
    assert msg.sender == owner, "owner"
    self.allowed[account] = False
    self.removed[account] = True
    log AllowedSet(account=account, allowed=False)


@external
def set_adder(account: address, ok: bool):
    """
    @notice Name or remove an adder.
    @dev Reverts: `owner`.
    @custom:caller The owner
    """
    assert msg.sender == owner, "owner"
    self.adder[account] = ok
    log AdderSet(account=account, allowed=ok)

# pragma version 0.4.3
# pragma evm-version cancun
"""@notice USDC that blocks an address, for the A8 test. The storage layout is
CoreSim's mock USDC, so a test swaps this code in at the USDC address once the
balances exist. Circle's USDC reverts a transfer to a blocklisted address."""

balanceOf: public(HashMap[address, uint256])
allowance: public(HashMap[address, HashMap[address, uint256]])
blocked: public(HashMap[address, bool])
paused: public(bool)


@external
def block_address(account: address):
    self.blocked[account] = True


@external
def set_paused(flag: bool):
    self.paused = flag


@external
def transfer(recipient: address, amount: uint256) -> bool:
    assert not self.paused, "Pausable: paused"
    assert not self.blocked[msg.sender] and not self.blocked[recipient], "Blacklistable: account is blacklisted"
    self.balanceOf[msg.sender] -= amount
    self.balanceOf[recipient] += amount
    return True

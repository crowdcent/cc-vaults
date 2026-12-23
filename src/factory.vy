# pragma version 0.4.3
# SPDX-License-Identifier: AGPL-3.0-only
# pragma evm-version cancun
"""
@title Vault factory
@notice Deploys a vault and makes the seed deposit in the same transaction.
        The vault code must match the hash that the factory got at its own deploy.
        `is_vault` lets anyone check that a vault runs the factory's approved code.
        The caller passes the code in, so the factory stores no copy of it.
"""

from ethereum.ercs import IERC20

from hyper_vyper import conversions

import vault

vault_code_hash: public(immutable(bytes32))  # the hash of the only vault code that `create` accepts
protocol_fee: public(immutable(uint256))  # bps of each vault's fee that goes to `protocol_recipient`
protocol_recipient: public(immutable(address))  # gets the protocol's cut of each vault's fee
is_vault: public(HashMap[address, bool])  # true for a vault that this factory deployed

event VaultCreated:
    vault: indexed(address)
    owner: indexed(address)
    seed: uint256


@deploy
def __init__(vault_code_hash_: bytes32, protocol_fee_: uint256, protocol_recipient_: address):
    """
    @notice Fix the vault code and the protocol fee that each vault copies.
    @dev The factory does not check the fee, and the vault constructor does.
    @param vault_code_hash_ The `keccak256` of the vault's deploy code, from `vyper -f bytecode src/vault.vy`
    @param protocol_fee_ The bps of each vault's fee that goes to `protocol_recipient_`
    """
    vault_code_hash = vault_code_hash_
    protocol_fee = protocol_fee_
    protocol_recipient = protocol_recipient_


@external
def create(
    vault_code: Bytes[30_000],
    name: String[64],
    symbol: String[32],
    owner: address,
    guardian: address,
    fee_recipient: address,
    policy: address,
    settings: uint256[vault.N_SETTINGS],
    dexes: DynArray[uint32, vault.MAX_DEXES],
    redeem_wait: uint256,
    timelock: uint256,
    mode: uint8,
    seed: uint256,
) -> address:
    """
    @notice Deploy a vault and make its seed deposit in the same transaction.
    @dev The factory checks only the code hash. Anyone can create a vault that names any
        address as its owner or guardian, and the factory's deployer chooses
        `vault_code_hash`, so `is_vault` proves only that this factory deployed the vault.
        The vault gets the arguments in order, with `protocol_fee` and `protocol_recipient`
        after `policy`, and no agent. Reverts: `vault code hash mismatch`, any vault
        constructor revert, and USDC's own error if the seed transfer fails.
    @param vault_code The vault's deploy code, about 25 KB. Its `keccak256` must equal `vault_code_hash`
    @param name The share token's name
    @param symbol The share token's symbol
    @param owner Not zero. Changed by `transfer_ownership`, then `accept_ownership`
    @param guardian The first guardian. Not zero. The owner adds and removes guardians with `set_guardian`
    @param fee_recipient Gets the fee shares. Not zero or the vault, and fixed for good. If its key is lost or stolen, the owner can only cut both fees to 0
    @param policy Zero for an open vault, or a contract with `allowed(account) -> bool`, such as the allowlist. Fixed for good. A call from `allowed` back to the vault reverts, except to `supportsInterface` and the getters of constants and immutables
    @param settings `FEE`, `DEPOSIT_LIMIT`, `PULL_LEVERAGE` and `MANAGEMENT_FEE`, inside their hard limits. Changed by `propose(0 to 3, value)`
    @param dexes The listed HIP-3 DEXes, as perp DEX indexes, with no duplicate. The owner lists one more with `propose(4, dex)`
    @param redeem_wait Seconds from a redemption request to its due hour, 1 day to 30 days. Fixed for good
    @param timelock Seconds a change waits, at least `redeem_wait` + 7 days. Fixed for good, with no upper limit, so 14 days typed in milliseconds is a timelock of about 38 years
    @param mode The HyperCore account mode: 1 standard or 2 unified. Fixed for good
    @param seed USDC, 6 decimals, at least $10. The caller approves it to the factory first, and its shares go to a dead address
    @return The vault's address
    @custom:caller Anyone
    """
    assert keccak256(vault_code) == vault_code_hash, "vault code hash mismatch"
    created: address = raw_create(
        vault_code,
        name,
        symbol,
        owner,
        guardian,
        fee_recipient,
        policy,
        protocol_fee,
        protocol_recipient,
        settings,
        dexes,
        redeem_wait,
        timelock,
        mode,
        seed,
    )
    assert extcall IERC20(conversions.usdc_address()).transferFrom(msg.sender, created, seed, default_return_value=True)
    self.is_vault[created] = True
    log VaultCreated(vault=created, owner=owner, seed=seed)
    return created

"""One keeper pass on CoreSim: it sends a call only when the call would succeed."""

import boa
import pytest
from helpers import (
    AGENT,
    ALICE,
    BOB,
    OWNER,
    PERIOD,
    USDC,
    WAIT,
    block_usdc,
    make_vault,
    request_deposit,
    request_redeem,
    settle,
)

from script.keeper import Core, run_pass

QUIET = Core(dexes=[])


@pytest.fixture
def deployed(sim):
    return make_vault(sim)


def to_settle(sim, vault, early=0):
    sim.advance(
        seconds=vault.last_settle() + PERIOD - early - boa.env.evm.patch.timestamp
    )


def test_no_breach_sends_nothing(deployed):
    assert run_pass(deployed.vault, QUIET) == []


def test_it_settles_when_due_and_not_before(sim, deployed):
    vault = deployed.vault
    to_settle(sim, vault, early=1)
    assert run_pass(vault, QUIET) == []
    sim.advance(seconds=1)
    assert run_pass(vault, QUIET) == ["settle"]
    assert vault.last_settle() == boa.env.evm.patch.timestamp


def test_it_checks_an_unlisted_dex_again_after_each_resume(sim, deployed):
    vault = deployed.vault
    sim.set_perp(vault, dex=1, usd=13 * USDC, ntl_pos=11 * USDC)
    sim.publish()
    core = Core(dexes=[1])
    assert run_pass(vault, core) == ["check_dex"]
    assert vault.deposits_stopped() and vault.agent() == AGENT
    # Deposits are already stopped, so the next pass finds nothing to send.
    assert run_pass(vault, core) == []
    with boa.env.prank(OWNER):
        vault.resume()
    assert run_pass(vault, core) == ["check_dex"]
    sim.set_perp(vault, dex=1, ntl_pos=0)  # the key closes the position
    sim.publish()
    with boa.env.prank(OWNER):
        vault.resume()
    assert run_pass(vault, core) == []


def test_it_checks_before_settle(sim, deployed):
    vault = deployed.vault
    sim.set_perp(vault, dex=1, usd=13 * USDC, ntl_pos=11 * USDC)
    sim.publish()
    to_settle(sim, vault)
    assert run_pass(vault, Core(dexes=[1])) == ["check_dex", "settle"]
    assert vault.deposits_stopped() and vault.agent() == AGENT


def test_it_claims_after_the_settle_and_skips_a_blocked_controller(sim, deployed):
    vault = deployed.vault
    for user in (ALICE, BOB):
        request_deposit(vault, user, 1_000 * USDC)
    to_settle(sim, vault)
    assert run_pass(vault, QUIET, [ALICE, BOB]) == [
        "settle",
        "claim",
        "claim",
    ]
    assert vault.balanceOf(ALICE) > 0 and vault.balanceOf(BOB) > 0
    request_redeem(vault, ALICE, vault.balanceOf(ALICE))
    request_redeem(vault, BOB, vault.balanceOf(BOB))
    sim.advance(seconds=WAIT + PERIOD)
    settle(sim, vault)  # pulls the cash
    settle(sim, vault)  # fills the redemptions
    block_usdc(sim, ALICE)
    assert run_pass(vault, QUIET, [ALICE, BOB]) == ["claim"]
    assert vault.maxRedeem(ALICE) > 0 and vault.maxRedeem(BOB) == 0


def test_the_keeper_names_spot_tokens_the_value_does_not_count(monkeypatch):
    """A filled spot buy leaves a token that no check can tell from a gift, so the
    keeper names it for a person and a guardian. The vault's gas HYPE is not named."""
    from script import keeper

    balances = [
        {"coin": "USDC", "total": "5.0", "hold": "0.0"},
        {"coin": "HYPE", "total": "0.01", "hold": "0.0"},
        {"coin": "PURR", "total": "3.0", "hold": "0.0"},
    ]
    replies = {
        "spotClearinghouseState": {"balances": balances},
        "perpDexs": [None],
    }
    monkeypatch.setattr(keeper, "info", lambda kind, **body: replies[kind])
    assert keeper.read_core("0xvault", set()).tokens == ["PURR"]
    balances[1]["total"] = "2.0"
    assert keeper.read_core("0xvault", set()).tokens == ["HYPE", "PURR"]


def test_the_keeper_wakes_at_the_second_settle_is_due():
    """A depositor in the batch must have no time to pick the settle's moment."""
    from script.keeper import pause

    assert pause(last_settle=0, now=3600 - 7.5) == 7.5
    assert pause(last_settle=0, now=1000) == 60
    assert pause(last_settle=0, now=3600) == 2
    assert pause(last_settle=0, now=3700) == 60


def test_the_keeper_leaves_a_stalled_failing_or_rate_limited_node(monkeypatch):
    """On one afternoon a node stalled 20 minutes behind, one sent empty bodies and
    one rate limited every pass. The keeper must still find a node that settles."""
    import net
    import requests
    from boa.rpc import EthereumRPC

    ages = {"stalled": 1200, "a": 2, "b": 3}

    def head_age(url):
        if url == "empty":
            raise ValueError("Expecting value: line 1 column 1 (char 0)")
        return ages[url]

    def fetch(self, method, params):
        raise requests.HTTPError("429 Client Error: Too Many Requests")

    monkeypatch.setattr(net, "head_age", head_age)
    monkeypatch.setattr(EthereumRPC, "fetch", fetch)
    nodes = net.Nodes(["stalled", "empty", "a", "b"])
    nodes.choose()
    assert nodes._rpc_url == "a"
    with pytest.raises(requests.HTTPError):
        nodes.fetch("eth_blockNumber", [])
    nodes.choose()
    assert nodes._rpc_url == "b"
    ages["b"] = 1200  # a node that failed but is fresh beats a stalled one
    nodes.choose()
    assert nodes._rpc_url == "a"


def test_a_failed_event_read_keeps_what_it_found_and_the_pass_goes_on():
    from script.keeper import LOG_RANGE, LOG_READS, find_controllers

    controller = "0x" + "ab" * 20

    class Node:
        def __init__(self, head, broken=-1):
            self.head, self.broken = head, broken

        def fetch(self, method, params):
            if method == "eth_blockNumber":
                return hex(self.head)
            if int(params[0]["fromBlock"], 16) == self.broken:
                raise ValueError("an empty body")
            return [{"topics": ["0x", "0x" + "0" * 24 + controller[2:]]}]

    found = set()
    assert find_controllers(Node(2500, broken=LOG_RANGE), "0xv", 0, found) == LOG_RANGE
    assert found == {controller}
    # A restart catches up a few reads per pass, so the scan never delays a settle.
    assert find_controllers(Node(10**6), "0xv", 0, found) == LOG_READS * LOG_RANGE


def test_log_lines_show_a_node_by_its_host(monkeypatch, capsys):
    from script import keeper

    url = "https://node.example/v2/secret-key"
    monkeypatch.setattr(keeper, "RPCS", [url])
    keeper.log(error=f"429 Client Error for url: {url}")
    assert "secret-key" not in capsys.readouterr().out


def test_read_core_skips_none_dex_without_shifting_indices(monkeypatch):
    from script import keeper

    def fake_info(kind, **body):
        if kind == "spotClearinghouseState":
            return {"balances": [{"coin": "PURR", "total": "2.0", "hold": "0.0"}]}
        if kind == "perpDexs":
            return [None, None, {"name": "xyz"}, {"name": "broken"}]
        if body.get("dex") == "broken":
            raise RuntimeError("502 Bad Gateway")
        return {"assetPositions": [{"coin": "XYZ"}]}

    monkeypatch.setattr(keeper, "info", fake_info)
    core = keeper.read_core("0xvault", set())
    assert core.dexes == [2]
    assert core.tokens == ["PURR"]


def test_step_isolates_info_api_errors_and_claims_same_pass_and_catchup(sim, deployed):
    from script.keeper import step

    vault = deployed.vault

    class FakeScan:
        def __init__(self, head, events_by_from=None):
            self.head = head
            self.events_by_from = events_by_from or {}

        def fetch(self, method, params):
            if method == "eth_blockNumber":
                return hex(self.head)
            start = int(params[0]["fromBlock"], 16)
            return [
                {"topics": ["0x", "0x" + "0" * 24 + c[2:].lower()]}
                for c in self.events_by_from.get(start, [])
            ]

    # Alice requests a deposit; HyperCore info API raises 502.
    # step() must still run settle() and claim Alice in the SAME pass!
    request_deposit(vault, ALICE, 1_000 * USDC)
    to_settle(sim, vault)
    controllers = set()
    scan = FakeScan(head=10, events_by_from={0: [ALICE]})

    def broken_core(_user, _listed):
        raise RuntimeError("502 Bad Gateway")

    block, claimed_after, sent = step(
        vault, scan, controllers, 0, vault.last_settle(), read_core_fn=broken_core
    )
    assert sent == ["settle", "claim"]
    assert vault.balanceOf(ALICE) > 0
    assert claimed_after == vault.last_settle()
    assert block == 11

    # Idle pass between settles sends nothing.
    block, claimed_after, sent = step(
        vault, scan, controllers, block, claimed_after, read_core_fn=broken_core
    )
    assert sent == []

    # Bob was settled externally and discovered during catch-up while last_settle is unchanged.
    request_deposit(vault, BOB, 1_000 * USDC)
    settle(sim, vault)
    # Catch-up discovers Bob on a later pass where claimed_after already matches last_settle.
    scan2 = FakeScan(head=20, events_by_from={11: [BOB]})
    block, claimed_after, sent = step(
        vault, scan2, controllers, 11, vault.last_settle(), read_core_fn=broken_core
    )
    assert sent == ["claim"]
    assert vault.balanceOf(BOB) > 0

    # Startup pass (claimed_after=None) claims already-settled controllers immediately.
    request_deposit(vault, ALICE, 500 * USDC)
    settle(sim, vault)
    _, _, sent = step(
        vault, FakeScan(head=20), controllers, 21, None, read_core_fn=broken_core
    )
    assert sent == ["claim"]
    assert vault.maxDeposit(ALICE) == 0

    # A transient RPC error during a claim does not advance claimed_after, so the next pass retries.
    request_deposit(vault, ALICE, 500 * USDC)
    settle(sim, vault)

    def flaky_dry_run(call, args):
        if call.__name__ == "claim":
            raise ConnectionError("RPC timeout")
        call(*args, simulate=True)

    _, claimed_after, sent = step(
        vault,
        FakeScan(head=20),
        controllers,
        21,
        0,
        dry_run=flaky_dry_run,
        read_core_fn=broken_core,
    )
    assert sent == [] and claimed_after is None
    _, claimed_after, sent = step(
        vault,
        FakeScan(head=20),
        controllers,
        21,
        claimed_after,
        read_core_fn=broken_core,
    )
    assert sent == ["claim"] and claimed_after == vault.last_settle()
    assert vault.maxDeposit(ALICE) == 0

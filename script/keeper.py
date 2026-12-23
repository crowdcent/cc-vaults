"""Call the vault's public jobs when they are due: check_dex, settle and claim.

  uv run script/keeper.py VAULT [--testnet]

The keeper does not look for breaches itself. Each minute it lists the calls that
the HyperCore info API makes possible, simulates each one, and sends only the
calls that would succeed. check_dex stops deposits only, so it fires again after
each resume() while the position is still open. The keeper writes each
sent call and each error as one JSON line on stdout. The signer is KEEPER_KEY, a new key that holds only gas HYPE.
KEEPER_RPC lists nodes, comma separated and best first, and KEEPER_LOGS_RPC lists
the nodes that read events, by default the same ones. Before each pass the keeper
takes the first node whose newest block is recent and that has not failed in the
last ten minutes, so a node that stalls, fails or rate limits costs a pass, not
the settle. Log lines show each node by its host only, so a key in a URL stays out.

After each settle, the keeper calls claim for each controller in a DepositRequest
or RedeemRequest event since KEEPER_FROM_BLOCK, the vault's deploy block. Without
KEEPER_FROM_BLOCK, the keeper finds only the requests made after it starts.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

import boa
from boa.contracts.base_evm_contract import BoaError
from eth_account import Account
from eth_utils import keccak
from net import NETS, Nodes, connect

TESTNET = "--testnet" in sys.argv
CHAIN, RPC, API, _ = NETS["testnet" if TESTNET else "mainnet"]
RPCS = os.environ.get("KEEPER_RPC", RPC).split(",")
LOGS_RPCS = os.environ.get("KEEPER_LOGS_RPC", ",".join(RPCS)).split(",")
# The public testnet RPC allows about 100 requests a minute, and
# a keeper that never stops needs a slower pace.
PACE = 1.5 if TESTNET and "KEEPER_RPC" not in os.environ else 0
SRC = Path(__file__).resolve().parents[1] / "src"
VAULT = next((a for a in sys.argv[1:] if not a.startswith("--")), None)
REQUESTS = [
    "0x" + keccak(text=f"{name}(address,address,uint256,address,uint256)").hex()
    for name in ("DepositRequest", "RedeemRequest")
]
LOG_RANGE = 1_000  # blocks per eth_getLogs call
# eth_getLogs calls per pass, so a restart's catch-up never delays a settle
LOG_READS = 10


@dataclass
class Core:
    """What the info API shows on the vault's HyperCore account."""

    dexes: list[int]  # unlisted perp DEXes with a position
    # spot tokens the value does not count
    tokens: list[str] = field(default_factory=list)


def log(**fields):
    line = json.dumps({"time": datetime.now(UTC).isoformat(), **fields}, default=str)
    for url in {*RPCS, *LOGS_RPCS}:
        line = line.replace(url, urlparse(url).netloc)
    print(line, flush=True)


GAS_HYPE = 1.0
PERIOD = 3600  # the vault's seconds between settles


def simulate(call, args):
    call(*args, simulate=True)


def _run_calls(v, core: Core, controllers=(), dry_run=simulate, with_settle=True):
    """Send each call whose dry run succeeds, and return (sent_names, had_transient_error)."""
    calls = [("check_dex", d) for d in core.dexes]
    if with_settle:
        calls += [("settle",)]
    calls += [("claim", a) for a in controllers]
    sent = []
    failed = False
    for name, *args in calls:
        call = getattr(v, name)
        try:
            dry_run(call, args)
        except BoaError:  # a revert means the call is not due
            continue
        except Exception as exc:  # noqa: BLE001  a node revert is not due, and any other error is logged
            if "execution reverted" not in str(exc):
                failed = True
                log(call=name, args=args, error=repr(exc)[:500])
            continue
        try:
            call(*args)
            sent.append(name)
            log(call=name, args=args)
        except Exception as exc:  # noqa: BLE001  log it and try again next pass
            failed = True
            log(call=name, args=args, error=repr(exc)[:500])
    return sent, failed


def run_pass(v, core: Core, controllers=(), dry_run=simulate, with_settle=True):
    """Send each call whose dry run succeeds, and return their names. A claim for
    each of `controllers` comes after settle, so it can claim what settle priced."""
    sent, _ = _run_calls(v, core, controllers, dry_run, with_settle)
    return sent


def node_dry_run(rpc, sender: str):
    """A dry run as one eth_call. The node runs it with its own precompiles.
    A local Titanoboa run needs 28 to 78 requests for each call, and the public RPC
    refuses that many for a keeper that runs all day."""

    def dry_run(call, args):
        data = "0x" + call.prepare_calldata(*args).hex()
        rpc.fetch(
            "eth_call",
            [
                {"from": sender, "to": str(call.contract.address), "data": data},
                "latest",
            ],
        )

    return dry_run


def info(kind: str, **body):
    request = urllib.request.Request(
        f"{API}/info",
        json.dumps({"type": kind, **body}).encode(),
        {"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=10) as reply:
        return json.load(reply)


def read_core(user: str, listed: set[int]) -> Core:
    """The vault's HyperCore account, with the listed DEXes left out. The value
    counts DEX 0 and each listed DEX, so check_dex never takes them. Each info
    endpoint is isolated so one failed read keeps every other result."""
    core = Core([])
    try:
        spot = info("spotClearinghouseState", user=user)["balances"]
        # No check covers a token that a filled spot buy leaves, because a gift looks the
        # same. The keeper names it, so a person looks and a guardian can stop the key.
        # HYPE up to GAS_HYPE is the vault's own gas.
        core.tokens = [
            b["coin"]
            for b in spot
            if b["coin"] != "USDC"
            and float(b["total"]) > (GAS_HYPE if b["coin"] == "HYPE" else 0)
        ]
    except Exception as exc:  # noqa: BLE001  one failed info call keeps the rest
        log(alert="HyperCore spotClearinghouseState failed", error=repr(exc)[:500])
    try:
        dexes = info("perpDexs")[1:]
    except Exception as exc:  # noqa: BLE001  one failed info call keeps the rest
        log(alert="HyperCore perpDexs failed", error=repr(exc)[:500])
        return core
    for dex, d in enumerate(dexes, start=1):
        if not d or dex in listed:
            continue
        try:
            s = info("clearinghouseState", user=user, dex=d["name"])
            if s["assetPositions"]:
                core.dexes.append(dex)
        except Exception as exc:  # noqa: BLE001  one failed DEX read keeps the rest
            log(
                alert="HyperCore clearinghouseState failed",
                dex=dex,
                error=repr(exc)[:500],
            )
    return core


def find_controllers(rpc, vault: str, start: int, controllers: set[str]) -> int:
    """Add each controller of a request in the blocks from `start` on, and return
    the next block to read. A failed read keeps the controllers found before it, so
    a rate limit never sends the next pass back to the deploy block."""
    low = start
    try:
        end = min(
            int(rpc.fetch("eth_blockNumber", []), 16), start + LOG_READS * LOG_RANGE - 1
        )
        for low in range(start, end + 1, LOG_RANGE):
            query = {
                "address": vault,
                "fromBlock": hex(low),
                "toBlock": hex(min(low + LOG_RANGE - 1, end)),
                "topics": [REQUESTS],
            }
            logs = rpc.fetch("eth_getLogs", [query])
            controllers.update("0x" + e["topics"][1][-40:] for e in logs)
    except Exception as exc:  # noqa: BLE001  the pass goes on to settle
        log(error=repr(exc)[:500])
        return low
    return end + 1


def choose(*clients: Nodes):
    for nodes in clients:
        if not nodes.choose():
            log(alert="no node has a recent block", nodes=nodes.urls)


def pause(last_settle: int, now: float) -> float:
    """Seconds until the next pass. Anyone can call settle once it is due, so a
    depositor in the batch could wait for marks that lag in their favour. The
    keeper wakes at the second settle is due, which leaves them no time to choose."""
    due = last_settle + PERIOD - now
    if due > 0:
        return min(60, due)
    return 2 if due > -60 else 60  # the latest block can trail the clock


def step(
    v,
    scan,
    controllers: set[str],
    block: int,
    claimed_after: int | None,
    dry_run=simulate,
    read_core_fn=read_core,
) -> tuple[int, int | None, list[str]]:
    """Run one keeper iteration: scan request logs, isolate optional HyperCore API
    reads, run check_dex + settle, then claim on startup, catch-up or a new settle."""
    found = set(controllers)
    block = find_controllers(scan, v.address, block, found)
    new_controllers = found - controllers
    try:
        core = read_core_fn(v.address, set(v.listed_dexes()))
    except Exception as exc:  # noqa: BLE001  an info API error never blocks settle or claims
        log(
            alert="HyperCore info API failed; skipping check_dex", error=repr(exc)[:500]
        )
        core = Core([])
    if core.tokens:
        log(alert="spot tokens the value does not count", tokens=core.tokens)
    sent = run_pass(v, core, (), dry_run)
    now_settle = v.last_settle()
    if claimed_after is None or now_settle != claimed_after:
        claims = sorted(found)
    elif new_controllers:
        claims = sorted(new_controllers)
    else:
        claims = ()
    failed = False
    if claims:
        claimed, failed = _run_calls(v, Core([]), claims, dry_run, with_settle=False)
        sent += claimed
    controllers.update(found)
    return block, (None if failed else now_settle), sent


def main():
    if not VAULT:
        sys.exit(__doc__)
    signer = Account.from_key(os.environ["KEEPER_KEY"])
    rpc, scan = Nodes(RPCS, PACE), Nodes(LOGS_RPCS, PACE)
    choose(rpc, scan)
    connect(rpc, signer, CHAIN)
    v = boa.load_partial(str(SRC / "vault.vy")).at(VAULT)
    controllers: set[str] = set()
    block = int(
        os.environ.get("KEEPER_FROM_BLOCK") or scan.fetch("eth_blockNumber", []), 0
    )
    claimed_after: int | None = None  # run an initial claim scan on startup
    dry_run = node_dry_run(rpc, signer.address)
    while True:
        choose(rpc, scan)
        try:
            block, claimed_after, _ = step(
                v, scan, controllers, block, claimed_after, dry_run
            )
        except Exception as exc:  # noqa: BLE001  an RPC error, so wait a pass
            log(error=repr(exc)[:500])
        time.sleep(pause(claimed_after or 0, time.time()))


if __name__ == "__main__":
    main()

"""What the scripts share to reach HyperEVM: the networks, one client over several
nodes, and a Titanoboa environment that signs as one key."""

import time

import boa
import requests
from boa.network import NetworkEnv
from hyper_vyper.testing import forward_precompiles
from hyper_vyper.testing.live import RetryingRPC

NETS = {  # chain id, public RPC, info API, USDC on HyperEVM
    "mainnet": (
        999,
        "https://rpc.hyperliquid.xyz/evm",
        "https://api.hyperliquid.xyz",
        "0xb88339CB7199b77E23DB6E890353E22632Ba630f",
    ),
    "testnet": (
        998,
        "https://rpc.hyperliquid-testnet.xyz/evm",
        "https://api.hyperliquid-testnet.xyz",
        "0x2B3370eE501B4a559b57D449569354196457D8Ab",
    ),
}
STALE = 60  # seconds behind the clock at which a node's newest block is too old
REST = 600  # seconds a node sits out after it fails


def head_age(url: str) -> float:
    """Seconds since the node's newest block."""
    body = {"jsonrpc": "2.0", "id": 0, "method": "eth_getBlockByNumber"}
    body["params"] = ["latest", False]
    block = requests.post(url, json=body, timeout=10).json()["result"]
    return time.time() - int(block["timestamp"], 16)


class Nodes(RetryingRPC):
    """Several nodes behind one client, best first. `choose` picks the node for the
    next run of calls, so a send and its receipt use one node."""

    def __init__(self, urls: list[str], pace: float = 0, attempts: int = 2):
        super().__init__(urls[0], attempts)
        self.urls, self.pace = urls, pace
        self.failed: dict[str, float] = {}  # node -> time of its last failure

    def fetch(self, method, params):
        time.sleep(self.pace)
        try:
            return super().fetch(method, params)
        except Exception as exc:
            if "revert" not in str(exc).lower():
                self.failed[self._rpc_url] = time.time()
            raise

    def choose(self) -> bool:
        """Use the first node that has a recent block and no failure in REST
        seconds, or else the first node with a recent block. False if none has one."""
        fresh = []
        for url in self.urls:
            try:
                if head_age(url) < STALE:
                    fresh.append(url)
            except Exception:  # noqa: BLE001  any failure makes the node unusable
                self.failed[url] = time.time()
        rested = [u for u in fresh if time.time() - self.failed.get(u, 0) > REST]
        self._rpc_url = (rested or fresh or [self._rpc_url])[0]
        return bool(fresh)


def connect(rpc: Nodes, signer, chain: int):
    """Point Titanoboa at the chain, with the HyperCore precompiles read from it."""
    forward_precompiles(rpc)
    # HyperEVM has no debug_traceCall, so Titanoboa reads state as it needs it.
    env = NetworkEnv(rpc, fork_try_prefetch_state=False)
    env.suppress_debug_tt()
    boa.set_env(env)
    env.add_account(signer, force_eoa=True)
    assert env.evm.patch.chain_id == chain, f"not chain {chain}"

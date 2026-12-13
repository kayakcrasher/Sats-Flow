"""Central config. Every tunable lives here — nothing hardcoded elsewhere."""

import os
from pathlib import Path

# --- Fee ---
FEE_PERCENT = float(os.getenv("SATFLOW_FEE_PERCENT", "0.01"))
GNOME_BTC_ADDRESS = os.getenv("SATFLOW_GNOME_BTC_ADDRESS", "")
GNOME_XMR_ADDRESS = os.getenv("SATFLOW_GNOME_XMR_ADDRESS", "")

# --- Price feed ---
PRICE_SOURCE = os.getenv("SATFLOW_PRICE_SOURCE", "kraken")
PRICE_CACHE_TTL = int(os.getenv("SATFLOW_PRICE_CACHE_TTL", "60"))

# --- Bitcoin backend ---
BTC_BACKEND = os.getenv("SATFLOW_BTC_BACKEND", "public")   # "public" | "node"
BTC_NETWORK = os.getenv("SATFLOW_BTC_NETWORK", "signet").strip().lower()
if BTC_NETWORK not in {"signet", "mainnet"}:
    raise ValueError("SATFLOW_BTC_NETWORK must be signet or mainnet")
BTC_API_URL = (
    "https://mempool.space/signet/api"
    if BTC_NETWORK == "signet"
    else "https://mempool.space/api"
)
BTC_ADDRESS_HRP = "tb" if BTC_NETWORK == "signet" else "bc"
BTC_NODE_RPC = os.getenv("SATFLOW_BTC_NODE_RPC", "")
ELECTRS_URL = os.getenv("SATFLOW_ELECTRS_URL", "")
BTC_XPUB = os.getenv("SATFLOW_BTC_XPUB", "")

# --- Monero backend ---
XMR_BACKEND = os.getenv("SATFLOW_XMR_BACKEND", "remote")   # "remote" | "local" | "mock"
XMR_WALLET_RPC = os.getenv("SATFLOW_XMR_WALLET_RPC", "")
XMR_NODE_RPC = os.getenv("SATFLOW_XMR_NODE_RPC", "")

# --- Storage ---
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DB_PATH = Path(os.getenv("SATFLOW_DB_PATH", str(_PROJECT_ROOT / "data" / "satsflow.db")))

# --- Session ---
SESSION_TIMEOUT = int(os.getenv("SATFLOW_SESSION_TIMEOUT", "900"))

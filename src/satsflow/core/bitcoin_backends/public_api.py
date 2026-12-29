"""Bitcoin backend using mempool.space's public Esplora-style API.

Watch-only. Can operate in two modes:
  - Real xpub: derives BIP84 addresses from an extended public key.
  - Dev mode: deterministic placeholder addresses for local development.
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass

import requests

from satsflow import config
from satsflow.core.bip32 import Bip32Error, xpub_receive_address
from satsflow.core.bitcoin_backends.base import (
    AddressGenerationError,
    BitcoinBackend,
    BitcoinBackendError,
    PaymentCheckError,
    PaymentResult,
    PaymentStatus,
)

MEMPOOL_API = config.BTC_API_URL
REQUEST_TIMEOUT = 8.0
# Esplora serves 25 chain txs per page; follow /txs/chain until a short page.
PAGE_SIZE = 25
MAX_TX_PAGES = 8


@dataclass
class _AddressState:
    """In-memory record of generated addresses."""
    label: str
    address: str
    derivation_index: int
    created_at: float


class PublicAPIBackend(BitcoinBackend):
    """mempool.space-backed watch-only Bitcoin backend."""

    def __init__(
        self,
        session: requests.Session | None = None,
        xpub: str | None = None,
    ) -> None:
        self._session = session or requests.Session()
        self._xpub = xpub
        self._next_index = 0
        self._addresses: dict[str, _AddressState] = {}

    def set_xpub(self, xpub: str | None) -> None:
        """Set or clear the active xpub. Pass None to revert to dev mode."""
        self._xpub = xpub

    def get_new_address(self, label: str) -> str:
        return self.get_address_at_index(label, self._next_index)

    def get_address_at_index(self, label: str, index: int) -> str:
        if index < 0:
            raise AddressGenerationError("derivation index must be non-negative")
        self._next_index = max(self._next_index, index + 1)

        if self._xpub:
            try:
                address = xpub_receive_address(
                    self._xpub, index, hrp=config.BTC_ADDRESS_HRP
                )
            except Bip32Error as exc:
                raise AddressGenerationError(f"xpub derivation failed: {exc}") from exc
        else:
            address = self._dev_placeholder(label, index)

        self._addresses[address] = _AddressState(
            label=label,
            address=address,
            derivation_index=index,
            created_at=time.time(),
        )
        return address

    def _dev_placeholder(self, label: str, index: int) -> str:
        seed = f"{label}:{index}".encode()
        digest = hashlib.sha256(seed).hexdigest()
        return "bc1qdev" + digest[:34]

    def check_payment(
        self,
        address: str,
        expected_sats: int,
        min_confirmations: int = 1,
    ) -> PaymentResult:
        """Sum every output ever paid to `address` and classify the invoice.

        `received_sats` is gross lifetime inflow: an output is counted when it
        arrives and never subtracted again when the creator sweeps the funds,
        so an invoice that was paid stays paid. This is deliberately *not* the
        address balance — see get_balance() for that.
        """
        try:
            txs = self._fetch_address_txs(address)
            tip_height = self._fetch_tip_height()
        except BitcoinBackendError:
            raise
        except Exception as exc:
            raise PaymentCheckError(str(exc)) from exc

        payments: list[tuple[int, int, str | None]] = []
        for tx in txs:
            status_data = tx.get("status") or {}
            confirmed = bool(status_data.get("confirmed"))
            block_height = status_data.get("block_height")
            confirmations = (
                max(0, tip_height - int(block_height) + 1)
                if confirmed and block_height is not None
                else 0
            )
            txid = tx.get("txid")
            for output in tx.get("vout", []):
                if output.get("scriptpubkey_address") == address:
                    value = int(output.get("value", 0))
                    if value > 0:
                        payments.append((value, confirmations, txid))

        received = sum(value for value, _, _ in payments)
        if received == 0:
            return PaymentResult(
                status=PaymentStatus.NOT_FOUND,
                received_sats=0,
                expected_sats=expected_sats,
                confirmations=0,
                txid=None,
            )

        eligible = sorted(
            (p for p in payments if p[1] >= min_confirmations),
            key=lambda p: p[1],
            reverse=True,
        )
        eligible_total = sum(value for value, _, _ in eligible)

        if eligible_total >= expected_sats:
            accumulated = 0
            confirmations = 0
            txid = None
            for value, confs, candidate_txid in eligible:
                accumulated += value
                confirmations = confs
                txid = candidate_txid
                if accumulated >= expected_sats:
                    break
            status = (
                PaymentStatus.OVERPAID
                if eligible_total > expected_sats
                else PaymentStatus.CONFIRMED
            )
        elif received >= expected_sats:
            status = PaymentStatus.PENDING
            confirmations = max((confs for _, confs, _ in payments), default=0)
            txid = next((tx for _, _, tx in payments if tx), None)
        else:
            status = PaymentStatus.UNDERPAID
            confirmations = max((confs for _, confs, _ in payments), default=0)
            txid = next((tx for _, _, tx in payments if tx), None)

        return PaymentResult(
            status=status,
            received_sats=received,
            expected_sats=expected_sats,
            confirmations=confirmations,
            txid=txid,
        )

    def get_balance(self, address: str) -> int:
        """Net unspent balance at `address` (funded minus spent).

        Unlike check_payment(), this does drop outputs that have been spent
        again, so it goes to zero once the funds are swept.
        """
        stats = self._fetch_address_stats(address)
        chain = stats["chain_stats"]
        return chain.get("funded_txo_sum", 0) - chain.get("spent_txo_sum", 0)

    def _fetch_address_stats(self, address: str) -> dict:
        url = f"{MEMPOOL_API}/address/{address}"
        try:
            resp = self._session.get(url, timeout=REQUEST_TIMEOUT)
        except requests.RequestException as exc:
            raise PaymentCheckError(f"request failed: {exc}") from exc

        if resp.status_code != 200:
            raise PaymentCheckError(f"http {resp.status_code} for {address}")

        try:
            data = resp.json()
        except ValueError as exc:
            raise PaymentCheckError("response not valid JSON") from exc

        chain = data.get("chain_stats", {})
        mempool = data.get("mempool_stats", {})

        funded = chain.get("funded_txo_sum", 0) + mempool.get("funded_txo_sum", 0)
        spent = chain.get("spent_txo_sum", 0) + mempool.get("spent_txo_sum", 0)

        return {
            "funded_sats": funded,
            "spent_sats": spent,
            "chain_stats": chain,
            "mempool_stats": mempool,
        }

    def _fetch_address_txs(self, address: str) -> list[dict]:
        """Every tx touching `address`, following Esplora pagination.

        /address/<addr>/txs returns one mempool page plus at most 25 chain
        txs, so an address with a longer history would otherwise have its
        earlier payments silently dropped from the total.
        """
        txs = self._fetch_json_list(f"{MEMPOOL_API}/address/{address}/txs", address)
        for _ in range(MAX_TX_PAGES - 1):
            if len(txs) < PAGE_SIZE:
                break
            last_txid = txs[-1].get("txid")
            if not last_txid:
                break
            page = self._fetch_json_list(
                f"{MEMPOOL_API}/address/{address}/txs/chain/{last_txid}", address
            )
            txs.extend(page)
            if len(page) < PAGE_SIZE:
                break
        return txs

    def _fetch_json_list(self, url: str, address: str) -> list[dict]:
        try:
            resp = self._session.get(url, timeout=REQUEST_TIMEOUT)
        except requests.RequestException as exc:
            raise PaymentCheckError(f"request failed: {exc}") from exc
        if resp.status_code != 200:
            raise PaymentCheckError(f"http {resp.status_code} for {address}")
        try:
            data = resp.json()
        except ValueError as exc:
            raise PaymentCheckError("response not valid JSON") from exc
        if not isinstance(data, list):
            raise PaymentCheckError("transaction response was not a list")
        return data

    def _fetch_tip_height(self) -> int:
        url = f"{MEMPOOL_API}/blocks/tip/height"
        try:
            resp = self._session.get(url, timeout=REQUEST_TIMEOUT)
        except requests.RequestException as exc:
            raise PaymentCheckError(f"request failed: {exc}") from exc
        if resp.status_code != 200:
            raise PaymentCheckError(f"http {resp.status_code} reading block tip")
        try:
            return int(resp.text.strip())
        except ValueError as exc:
            raise PaymentCheckError("block tip response was not an integer") from exc

    @staticmethod
    def _estimate_confirmations(chain_stats: dict) -> int:
        return 1 if chain_stats.get("tx_count", 0) > 0 else 0

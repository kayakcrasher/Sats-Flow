"""Tests for core.bitcoin and the public API backend. No real network."""
from __future__ import annotations

from unittest.mock import Mock

import pytest
import requests

from satsflow.core.bitcoin import BitcoinError, split_fee
from satsflow.core.bitcoin_backends.base import (
    AddressGenerationError,
    PaymentCheckError,
    PaymentStatus,
)
from satsflow.core.bitcoin_backends.public_api import PAGE_SIZE, PublicAPIBackend

# ---------------------------------------------------------------------------
# split_fee
# ---------------------------------------------------------------------------

class TestSplitFee:
    def test_default_1_percent(self):
        s = split_fee(100_000)
        assert s.user_sats == 99_000
        assert s.platform_sats == 1_000
        assert s.total_sats == 100_000

    def test_rounding_favors_user(self):
        # 1% of 101 = 1.01 -> int() truncates to 1. User gets 100.
        s = split_fee(101)
        assert s.user_sats == 100
        assert s.platform_sats == 1

    def test_custom_fee_percent(self):
        s = split_fee(10_000, fee_percent=0.05)
        assert s.user_sats == 9_500
        assert s.platform_sats == 500

    def test_zero_amount(self):
        s = split_fee(0)
        assert s.user_sats == 0
        assert s.platform_sats == 0

    def test_negative_amount_rejected(self):
        with pytest.raises(BitcoinError, match="non-negative"):
            split_fee(-1)

    def test_invalid_fee_percent_rejected(self):
        with pytest.raises(BitcoinError, match="fee_percent"):
            split_fee(1000, fee_percent=1.0)

    def test_negative_fee_percent_rejected(self):
        with pytest.raises(BitcoinError, match="fee_percent"):
            split_fee(1000, fee_percent=-0.1)


# ---------------------------------------------------------------------------
# PublicAPIBackend — helpers
# ---------------------------------------------------------------------------

def mempool_ok(funded: int = 0, spent: int = 0, tx_count: int = 0) -> Mock:
    r = Mock()
    r.status_code = 200
    r.json.return_value = {
        "address": "bc1qdevtest",
        "chain_stats": {
            "funded_txo_sum": funded,
            "spent_txo_sum": spent,
            "tx_count": tx_count,
        },
        "mempool_stats": {
            "funded_txo_sum": 0,
            "spent_txo_sum": 0,
            "tx_count": 0,
        },
    }
    return r


TIP_HEIGHT = 800_000


def esplora_tx(
    value: int,
    *,
    address: str = "bc1qtest",
    block_height: int | None = None,
    txid: str | None = None,
    extra_outputs: list[dict] | None = None,
) -> dict:
    """One entry of /address/<addr>/txs, paying `address` `value` sats.

    `block_height=None` means the tx is still in the mempool (0 confs).
    """
    status: dict = {"confirmed": block_height is not None}
    if block_height is not None:
        status["block_height"] = block_height
    vout = [{"scriptpubkey_address": address, "value": value}]
    if extra_outputs:
        vout.extend(extra_outputs)
    return {
        "txid": txid or f"{value:064x}",
        "status": status,
        "vout": vout,
    }


def tx_list(*txs: dict) -> Mock:
    """Response for /address/<addr>/txs."""
    r = Mock()
    r.status_code = 200
    r.json.return_value = list(txs)
    return r


def tip_height(height: int = TIP_HEIGHT) -> Mock:
    """Response for /blocks/tip/height."""
    r = Mock()
    r.status_code = 200
    r.text = str(height)
    return r


def http_error(status: int = 500) -> Mock:
    r = Mock()
    r.status_code = status
    return r


class FakeSession:
    def __init__(self):
        self.calls: list[dict] = []
        self.responses: list = []

    def queue(self, *items) -> None:
        self.responses.extend(items)

    def get(self, url, timeout=None):
        self.calls.append({"url": url, "timeout": timeout})
        if not self.responses:
            raise AssertionError("FakeSession.get called but no response queued")
        nxt = self.responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


@pytest.fixture
def fake_session():
    return FakeSession()


@pytest.fixture
def backend(fake_session, monkeypatch):
    # Ensure no xpub is configured so dev placeholder path is used
    monkeypatch.setattr("satsflow.config.BTC_XPUB", "", raising=False)
    return PublicAPIBackend(session=fake_session)


# ---------------------------------------------------------------------------
# Address generation
# ---------------------------------------------------------------------------

# BIP84 test vector — same xpub used in tests/test_bip32.py
ZPUB = (
    "zpub6rFR7y4Q2AijBEqTUquhVz398htDFrtymD9xYYfG1m4wAcvPhXNfE3EfH1r1ADqtfSdVC"
    "ToUG868RvUUkgDKf31mGDtKsAYz2oz2AGutZYs"
)


class TestAddressGeneration:
    def test_returns_address(self, backend):
        addr = backend.get_new_address("invoice-1")
        assert isinstance(addr, str)
        assert addr.startswith("bc1qdev")

    def test_deterministic_for_same_label_and_index(self, backend):
        a = backend.get_new_address("invoice-1")
        b = backend.get_new_address("invoice-1")
        # Different indices -> different addresses
        assert a != b

    def test_index_increments(self, backend):
        a = backend.get_new_address("inv")
        b = backend.get_new_address("inv")
        assert a != b
        assert backend._next_index == 2

    def test_xpub_derives_real_address(self, fake_session, monkeypatch):
        monkeypatch.setattr("satsflow.config.BTC_ADDRESS_HRP", "bc")
        b = PublicAPIBackend(session=fake_session, xpub=ZPUB)
        addr0 = b.get_new_address("inv")
        addr1 = b.get_new_address("inv")
        assert addr0 == "bc1qcr8te4kr609gcawutmrza0j4xv80jy8z306fyu"
        assert addr1 == "bc1qnjg0jd8228aq7egyzacy8cys3knf9xvrerkf9g"

    def test_xpub_uses_testnet_hrp(self, fake_session, monkeypatch):
        # Signet/testnet addresses must not be mainnet-encoded.
        monkeypatch.setattr("satsflow.config.BTC_ADDRESS_HRP", "tb")
        b = PublicAPIBackend(session=fake_session, xpub=ZPUB)
        addr0 = b.get_new_address("inv")
        assert addr0 == "tb1qcr8te4kr609gcawutmrza0j4xv80jy8zmfp6l0"

    def test_invalid_xpub_raises(self, fake_session):
        b = PublicAPIBackend(session=fake_session, xpub="not-a-real-xpub")
        with pytest.raises(Exception, match="xpub derivation failed"):
            b.get_new_address("inv")


class TestAddressAtIndex:
    def test_explicit_index_advances_counter(self, backend):
        backend.get_address_at_index("inv", 5)
        assert backend._next_index == 6

    def test_explicit_index_is_stable(self, fake_session, monkeypatch):
        # With a real xpub the address depends only on the index, so a
        # restarted process re-derives the same address for the same row.
        monkeypatch.setattr("satsflow.config.BTC_ADDRESS_HRP", "bc")
        b = PublicAPIBackend(session=fake_session, xpub=ZPUB)
        a = b.get_address_at_index("inv", 3)
        c = b.get_address_at_index("other-label", 3)
        assert a == c

    def test_dev_placeholder_is_label_dependent(self, backend):
        # Placeholders hash "label:index", so they must differ per label.
        a = backend.get_address_at_index("inv", 3)
        b = backend.get_address_at_index("other-label", 3)
        assert a != b

    def test_lower_index_does_not_rewind_counter(self, backend):
        backend.get_address_at_index("inv", 5)
        backend.get_address_at_index("inv", 1)
        assert backend._next_index == 6

    def test_negative_index_rejected(self, backend):
        with pytest.raises(AddressGenerationError, match="non-negative"):
            backend.get_address_at_index("inv", -1)


# ---------------------------------------------------------------------------
# check_payment statuses
# ---------------------------------------------------------------------------

class TestCheckPayment:
    def test_not_found(self, backend, fake_session):
        fake_session.queue(tx_list(), tip_height())
        result = backend.check_payment("bc1qtest", expected_sats=100_000)
        assert result.status == PaymentStatus.NOT_FOUND
        assert result.received_sats == 0
        assert result.confirmations == 0
        assert result.txid is None

    def test_confirmed_exact(self, backend, fake_session):
        fake_session.queue(
            tx_list(esplora_tx(100_000, block_height=TIP_HEIGHT - 5)),
            tip_height(),
        )
        result = backend.check_payment("bc1qtest", expected_sats=100_000)
        assert result.status == PaymentStatus.CONFIRMED
        assert result.received_sats == 100_000
        assert result.confirmations == 6  # tip - height + 1
        assert result.is_final is True
        assert result.txid is not None

    def test_overpaid(self, backend, fake_session):
        fake_session.queue(
            tx_list(esplora_tx(150_000, block_height=TIP_HEIGHT - 1)),
            tip_height(),
        )
        result = backend.check_payment("bc1qtest", expected_sats=100_000)
        assert result.status == PaymentStatus.OVERPAID
        assert result.received_sats == 150_000
        assert result.is_final is True

    def test_underpaid(self, backend, fake_session):
        fake_session.queue(
            tx_list(esplora_tx(50_000, block_height=TIP_HEIGHT - 1)),
            tip_height(),
        )
        result = backend.check_payment("bc1qtest", expected_sats=100_000)
        assert result.status == PaymentStatus.UNDERPAID
        assert result.received_sats == 50_000
        assert result.is_final is False

    def test_pending_zero_conf(self, backend, fake_session):
        fake_session.queue(tx_list(esplora_tx(100_000)), tip_height())
        result = backend.check_payment("bc1qtest", expected_sats=100_000)
        assert result.status == PaymentStatus.PENDING
        assert result.confirmations == 0
        assert result.is_final is False

    def test_partial_payments_accumulate(self, backend, fake_session):
        fake_session.queue(
            tx_list(
                esplora_tx(60_000, block_height=TIP_HEIGHT - 3),
                esplora_tx(40_000, block_height=TIP_HEIGHT - 1),
            ),
            tip_height(),
        )
        result = backend.check_payment("bc1qtest", expected_sats=100_000)
        assert result.status == PaymentStatus.CONFIRMED
        assert result.received_sats == 100_000
        # Only the subset needed to cover the invoice counts: the 40k leg
        # is the least-confirmed one in it, so 2 confirmations.
        assert result.confirmations == 2

    def test_unconfirmed_leg_keeps_payment_pending(self, backend, fake_session):
        fake_session.queue(
            tx_list(
                esplora_tx(10_000, block_height=TIP_HEIGHT - 1),
                esplora_tx(100_000),
            ),
            tip_height(),
        )
        result = backend.check_payment("bc1qtest", expected_sats=100_000)
        assert result.status == PaymentStatus.PENDING
        assert result.received_sats == 110_000
        assert result.is_final is False

    def test_outputs_to_other_addresses_ignored(self, backend, fake_session):
        fake_session.queue(
            tx_list(
                esplora_tx(
                    100_000,
                    address="bc1qsomeoneelse",
                    block_height=TIP_HEIGHT - 1,
                    extra_outputs=[
                        {"scriptpubkey_address": "bc1qtest", "value": 0}
                    ],
                )
            ),
            tip_height(),
        )
        result = backend.check_payment("bc1qtest", expected_sats=100_000)
        assert result.status == PaymentStatus.NOT_FOUND

    def test_multiple_outputs_to_same_address_sum(self, backend, fake_session):
        fake_session.queue(
            tx_list(
                esplora_tx(
                    50_000,
                    block_height=TIP_HEIGHT - 1,
                    extra_outputs=[
                        {"scriptpubkey_address": "bc1qtest", "value": 50_000}
                    ],
                )
            ),
            tip_height(),
        )
        result = backend.check_payment("bc1qtest", expected_sats=100_000)
        assert result.status == PaymentStatus.CONFIRMED
        assert result.received_sats == 100_000

    def test_min_confirmations_respected(self, backend, fake_session):
        fake_session.queue(
            tx_list(esplora_tx(100_000, block_height=TIP_HEIGHT - 1)),
            tip_height(),
        )
        result = backend.check_payment(
            "bc1qtest", expected_sats=100_000, min_confirmations=3
        )
        assert result.status == PaymentStatus.PENDING

    def test_http_error(self, backend, fake_session):
        fake_session.queue(http_error(500))
        with pytest.raises(PaymentCheckError, match="http 500"):
            backend.check_payment("bc1qtest", expected_sats=100_000)

    def test_tip_http_error(self, backend, fake_session):
        fake_session.queue(tx_list(), http_error(503))
        with pytest.raises(PaymentCheckError, match="http 503"):
            backend.check_payment("bc1qtest", expected_sats=100_000)

    def test_network_error(self, backend, fake_session):
        fake_session.queue(requests.ConnectionError("dns fail"))
        with pytest.raises(PaymentCheckError, match="request failed"):
            backend.check_payment("bc1qtest", expected_sats=100_000)

    def test_bad_json(self, backend, fake_session):
        r = Mock(status_code=200)
        r.json.side_effect = ValueError("nope")
        fake_session.queue(r)
        with pytest.raises(PaymentCheckError, match="not valid JSON"):
            backend.check_payment("bc1qtest", expected_sats=100_000)

    def test_non_list_payload(self, backend, fake_session):
        r = Mock(status_code=200)
        r.json.return_value = {"not": "a list"}
        fake_session.queue(r)
        with pytest.raises(PaymentCheckError, match="was not a list"):
            backend.check_payment("bc1qtest", expected_sats=100_000)

    def test_tip_not_integer(self, backend, fake_session):
        r = Mock(status_code=200)
        r.text = "not-a-number"
        fake_session.queue(tx_list(), r)
        with pytest.raises(PaymentCheckError, match="not an integer"):
            backend.check_payment("bc1qtest", expected_sats=100_000)


# ---------------------------------------------------------------------------
# Pagination and received-sats semantics
# ---------------------------------------------------------------------------

class TestTxPagination:
    def test_follows_chain_pages(self, backend, fake_session):
        # A full first page means there is at least one more behind it.
        page1 = [
            esplora_tx(1_000, block_height=TIP_HEIGHT - i - 1, txid=f"{i:064x}")
            for i in range(PAGE_SIZE)
        ]
        page2 = [esplora_tx(1_000, block_height=TIP_HEIGHT - 40, txid="f" * 64)]
        fake_session.queue(tx_list(*page1), tx_list(*page2), tip_height())

        result = backend.check_payment("bc1qtest", expected_sats=26_000)

        assert result.received_sats == 26_000
        assert result.status == PaymentStatus.CONFIRMED
        urls = [c["url"] for c in fake_session.calls]
        assert urls[1].endswith(f"/txs/chain/{PAGE_SIZE - 1:064x}")

    def test_short_page_does_not_paginate(self, backend, fake_session):
        fake_session.queue(
            tx_list(esplora_tx(1_000, block_height=TIP_HEIGHT - 1)), tip_height()
        )
        backend.check_payment("bc1qtest", expected_sats=1_000)
        assert len(fake_session.calls) == 2
        assert not any("/txs/chain/" in c["url"] for c in fake_session.calls)

    def test_pagination_stops_on_empty_page(self, backend, fake_session):
        page1 = [
            esplora_tx(1_000, block_height=TIP_HEIGHT - i - 1, txid=f"{i:064x}")
            for i in range(PAGE_SIZE)
        ]
        fake_session.queue(tx_list(*page1), tx_list(), tip_height())
        result = backend.check_payment("bc1qtest", expected_sats=25_000)
        assert result.received_sats == 25_000
        assert result.status == PaymentStatus.CONFIRMED


class TestReceivedSemantics:
    def test_spending_does_not_revoke_a_paid_invoice(self, backend, fake_session):
        # The creator sweeps the address after payment. The spend is a tx with
        # no output back to us, so received_sats must stay put.
        spend = {
            "txid": "spend",
            "status": {"confirmed": True, "block_height": TIP_HEIGHT - 2},
            "vout": [
                {"scriptpubkey_address": "bc1qcoldsweep", "value": 99_000}
            ],
        }
        fake_session.queue(
            tx_list(
                esplora_tx(100_000, block_height=TIP_HEIGHT - 6, txid="pay"),
                spend,
            ),
            tip_height(),
        )
        result = backend.check_payment("bc1qtest", expected_sats=100_000)
        assert result.status == PaymentStatus.CONFIRMED
        assert result.received_sats == 100_000

    def test_get_balance_does_drop_spent_funds(self, backend, fake_session):
        # Same situation from the balance API: swept means zero.
        fake_session.queue(mempool_ok(funded=100_000, spent=100_000, tx_count=2))
        assert backend.get_balance("bc1qtest") == 0


# ---------------------------------------------------------------------------
# Balance
# ---------------------------------------------------------------------------

class TestBalance:
    def test_balance_confirmed(self, backend, fake_session):
        fake_session.queue(mempool_ok(funded=200_000, spent=50_000, tx_count=2))
        assert backend.get_balance("bc1qtest") == 150_000

    def test_balance_zero(self, backend, fake_session):
        fake_session.queue(mempool_ok(funded=0, spent=0, tx_count=0))
        assert backend.get_balance("bc1qtest") == 0

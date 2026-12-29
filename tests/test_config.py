"""Tests for satsflow.config env parsing.

config is a module of constants evaluated at import time, so each test
reloads it under a patched environment and the fixture restores it
afterwards — otherwise the module would stay mutated for other tests.
"""
from __future__ import annotations

import importlib

import pytest

from satsflow import config


@pytest.fixture
def env_config(monkeypatch):
    """Reload satsflow.config with the given env vars set (None deletes)."""

    def _load(**env: str | None) -> object:
        for key, value in env.items():
            if value is None:
                monkeypatch.delenv(key, raising=False)
            else:
                monkeypatch.setenv(key, value)
        return importlib.reload(config)

    yield _load

    monkeypatch.undo()
    importlib.reload(config)


# ---------------------------------------------------------------------------
# Network selection
# ---------------------------------------------------------------------------

class TestBitcoinNetwork:
    def test_defaults_to_signet(self, env_config):
        cfg = env_config(SATFLOW_BTC_NETWORK=None)
        assert cfg.BTC_NETWORK == "signet"
        assert cfg.BTC_ADDRESS_HRP == "tb"
        assert cfg.BTC_API_URL == "https://mempool.space/signet/api"

    def test_mainnet_switches_api_and_hrp(self, env_config):
        cfg = env_config(SATFLOW_BTC_NETWORK="mainnet")
        assert cfg.BTC_NETWORK == "mainnet"
        assert cfg.BTC_ADDRESS_HRP == "bc"
        assert cfg.BTC_API_URL == "https://mempool.space/api"

    def test_value_is_normalized(self, env_config):
        cfg = env_config(SATFLOW_BTC_NETWORK="  MAINNET \n")
        assert cfg.BTC_NETWORK == "mainnet"
        assert cfg.BTC_ADDRESS_HRP == "bc"

    def test_unknown_network_rejected(self, env_config):
        # A typo must fail loudly instead of quietly deriving tb1 addresses.
        with pytest.raises(ValueError, match="SATFLOW_BTC_NETWORK"):
            env_config(SATFLOW_BTC_NETWORK="testnet")


# ---------------------------------------------------------------------------
# Numeric parsing
# ---------------------------------------------------------------------------

class TestParsing:
    def test_fee_percent(self, env_config):
        cfg = env_config(SATFLOW_FEE_PERCENT="0.025")
        assert cfg.FEE_PERCENT == 0.025

    def test_fee_percent_default(self, env_config):
        cfg = env_config(SATFLOW_FEE_PERCENT=None)
        assert cfg.FEE_PERCENT == 0.01

    def test_session_timeout(self, env_config):
        cfg = env_config(SATFLOW_SESSION_TIMEOUT="60")
        assert cfg.SESSION_TIMEOUT == 60

    def test_price_cache_ttl(self, env_config):
        cfg = env_config(SATFLOW_PRICE_CACHE_TTL="15")
        assert cfg.PRICE_CACHE_TTL == 15

    def test_non_numeric_ttl_rejected(self, env_config):
        with pytest.raises(ValueError):
            env_config(SATFLOW_PRICE_CACHE_TTL="not-a-number")


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------

class TestStoragePath:
    def test_db_path_default_is_under_project_root(self, env_config):
        cfg = env_config(SATFLOW_DB_PATH=None)
        assert cfg.DB_PATH.name == "satsflow.db"

    def test_db_path_override_is_honoured(self, env_config):
        cfg = env_config(SATFLOW_DB_PATH="/tmp/custom-sats.db")
        assert str(cfg.DB_PATH).endswith("custom-sats.db")

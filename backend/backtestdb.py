"""Compatibility alias for the new research backtester DB.

Old scanner-era code imported BacktestDB from this module.  New code should use
backtester.storage.ResearchBacktestDB directly.
"""
from __future__ import annotations

from backtester.storage import ResearchBacktestDB as BacktestDB

__all__ = ["BacktestDB"]

"""Leakage-resistant research backtester prototype.

This package is intentionally independent of the old scanner code.  The scanner
can be deleted without affecting the backtester.
"""

from .engine import BacktestEngine, BacktestRequest

__all__ = ["BacktestEngine", "BacktestRequest"]

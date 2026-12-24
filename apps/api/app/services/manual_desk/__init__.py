"""The Manual Desk: market facts, AI swing ideas and hand-approved paper trades.

Plan: docs/plans/manual-desk-plan-2026-12-24.md. Separate from the intraday,
swing and portfolio desks: its own settings, its own ``manual_*`` tables. It
shares only stored prices and calculation code with them. PAPER ONLY: nothing in
this package may import a broker-order or live-trading module
(``tests/test_manual_desk.py`` checks every import).

Phase 1 (this code): settings, the share universe, daily-history checks and the
NSE collectors. The ideas (Phase 2) and the paper ledger (Phase 3) follow.
"""

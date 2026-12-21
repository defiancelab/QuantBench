"""Recorded-book rolling-market probe (promoted into the main 71-family panel as PM-X1)."""

from cases.blind.bank import BLIND_CASES

EXTENSIONS = tuple(c for c in BLIND_CASES if c.case_id == "PM-X1")

"""Turning a fetched body into structured data."""

from .adapters import SCHEMA, decode_text, inspect
from .rules import extract

__all__ = ["SCHEMA", "decode_text", "extract", "inspect"]

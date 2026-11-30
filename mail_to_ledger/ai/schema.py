"""What a model must answer for one mail: a fixed schema, enforced by structured outputs and validated again here."""
from __future__ import annotations

from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


class MailKind(str, Enum):
    purchase = "purchase"
    payout = "payout"
    payout_request = "payout_request"
    refund = "refund"
    credentials = "credentials"
    passed = "passed"
    breached = "breached"
    target_reached = "target_reached"
    inactivity = "inactivity"
    support = "support"
    notice = "notice"
    marketing = "marketing"
    unknown = "unknown"


class Currency(str, Enum):
    USD = "USD"
    EUR = "EUR"
    USDT = "USDT"
    USDC = "USDC"
    BTC = "BTC"


class AISuggestion(BaseModel):
    kind: MailKind = Field(description="What the mail is about. 'unknown' when it does not say.")
    firm_key: Optional[str] = Field(description="The key of the firm from the list given, or null.")
    amount: Optional[str] = Field(description="The money amount exactly as a number with a dot (e.g. 1420.80), "
                                              "only if it is written as a number in the mail; else null.")
    currency: Optional[Currency] = Field(description="The amount's currency, or null.")
    order_ref: Optional[str] = Field(description="An order, invoice or payment reference copied exactly, or null.")
    login: Optional[str] = Field(description="A trading account number copied exactly, or null.")
    confidence: float = Field(ge=0, le=1, description="How sure you are, 0 to 1.")
    reason: str = Field(description="One short sentence: which words in the mail decided it.")

"""Read-only boundary for confirming an externally settled refund."""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class RefundConfirmation:
    settlement_id: str
    refund_id: str
    invoice_number: str
    amount_minor: int
    currency: str


class RefundConfirmationReader(Protocol):
    def confirmed(self, refund_id: str) -> RefundConfirmation | None:
        """Read an authoritative final settlement without initiating a transfer."""
        ...

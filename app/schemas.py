"""Request and response bodies for the banking API.

Pydantic validates every body before it reaches the database, so a bad amount
or a malformed UUID is a 422 from the framework instead of a 500 from SQL.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, Field, PlainSerializer, model_validator

# Money is DECIMAL(18,2) in the database. It goes out as a JSON string with two
# decimals ("1500.00") so a client in JavaScript or Postman never rounds it into
# a float and quietly loses cents.
Money = Annotated[Decimal, PlainSerializer(lambda value: f"{value:.2f}", return_type=str)]


class AccountCreate(BaseModel):
    owner_name: str = Field(min_length=1, max_length=200, examples=["Josam Tawadros"])
    initial_balance: Decimal = Field(
        default=Decimal("0.00"),
        ge=0,
        max_digits=18,
        decimal_places=2,
        description="Optional starting balance. Defaults to 0.00.",
    )


class AccountOut(BaseModel):
    account_id: uuid.UUID
    owner_name: str
    balance: Money
    created_at: datetime


class TransferCreate(BaseModel):
    from_account_id: uuid.UUID
    to_account_id: uuid.UUID
    amount: Decimal = Field(gt=0, max_digits=18, decimal_places=2, examples=["250.00"])
    idempotency_key: uuid.UUID | None = Field(
        default=None,
        description=(
            "Client-generated key for this transfer. Send the same key again and "
            "the API returns the original transfer instead of moving money twice. "
            "If omitted, the server generates one."
        ),
    )

    @model_validator(mode="after")
    def _accounts_must_differ(self) -> "TransferCreate":
        if self.from_account_id == self.to_account_id:
            raise ValueError("from_account_id and to_account_id must be different")
        return self


class TransferOut(BaseModel):
    transfer_id: uuid.UUID
    idempotency_key: uuid.UUID
    from_account_id: uuid.UUID
    to_account_id: uuid.UUID
    amount: Money
    created_at: datetime
    replayed: bool = Field(
        default=False,
        description="true when this transfer already existed and was returned as-is.",
    )


class TransferHistoryItem(BaseModel):
    direction: Literal["sent", "received"]
    transfer_id: uuid.UUID
    idempotency_key: uuid.UUID
    counterparty_account_id: uuid.UUID
    amount: Money
    created_at: datetime


class TransferHistory(BaseModel):
    account_id: uuid.UUID
    count: int = Field(description="Number of transfers in this page.")
    limit: int
    offset: int
    transfers: list[TransferHistoryItem]

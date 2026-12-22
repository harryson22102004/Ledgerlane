from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class MerchantCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)


class MerchantOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str


class OrderCreate(BaseModel):
    amount_paise: int = Field(gt=0, le=100_000_000_000)
    currency: str = Field(default="INR", pattern=r"^[A-Z]{3}$")
    merchant_reference: str | None = Field(default=None, max_length=100)
    metadata: dict[str, Any] = Field(default_factory=dict)


class AuthorizeRequest(BaseModel):
    approved: bool


class RefundRequest(BaseModel):
    amount_paise: int | None = Field(default=None, gt=0)
    reason: str = Field(default="CUSTOMER_REQUEST", max_length=80)


class SettlementRow(BaseModel):
    provider_reference: str = Field(min_length=1, max_length=100)
    amount_paise: int = Field(gt=0)


class ReconciliationRequest(BaseModel):
    expected: list[SettlementRow]
    settled: list[SettlementRow]

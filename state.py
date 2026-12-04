"""Request models and input validation for the trading API."""

from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

StockCategoryFilter = Literal["all", "trades", "observation", "delivery", "intraday"]


class PurchaseInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, allow_inf_nan=False)

    symbol: str = Field(min_length=1, max_length=20)
    quantity: int = Field(gt=0, le=1_000_000_000)
    buyPrice: float = Field(gt=0, le=1_000_000_000_000)
    purchaseDate: date
    category: Literal["delivery", "intraday"] = "delivery"
    transactionType: Literal["buy", "sell"] = "buy"
    sector: str = Field(default="", max_length=100)


class TradeInput(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    quantity: int = Field(gt=0, le=1_000_000_000)
    buyPrice: float = Field(gt=0, le=1_000_000_000_000)
    sellPrice: float | None = Field(default=None, ge=0, le=1_000_000_000_000)
    type: Literal["Delivery", "Intraday"] = "Delivery"


class ObservationInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    stockName: str = Field(min_length=1, max_length=200)
    observationCategory: str = Field(default="", max_length=100)
    listingDate: date
    description: str = Field(min_length=1, max_length=10000)


class IpoInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    ipoName: str = Field(min_length=1, max_length=200)
    ipoDate: date | None = None
    closeDate: date | None = None
    listingDate: date | None = None
    lotSize: int | None = Field(default=None, strict=True, gt=0, le=9_007_199_254_740_991)
    minimumInvestment: int | None = Field(default=None, strict=True, ge=0, le=9_007_199_254_740_991)
    priceRange: str = Field(default="", max_length=200)
    approxGmp: int | None = Field(default=None, strict=True, ge=-9_007_199_254_740_991, le=9_007_199_254_740_991)
    listingPrice: int | None = Field(default=None, strict=True, ge=0, le=9_007_199_254_740_991)
    issueSize: int | None = Field(default=None, strict=True, ge=0, le=9_007_199_254_740_991)
    participated: Literal["Yes", "No", "Need to Participate"] | None = None
    status: Literal["Allotted", "Not allotted", "Waiting", "Not participated", "After listing"] | None = None
    observations: str = Field(default="", max_length=10000)


class StockAnalysisInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    stockName: str = Field(min_length=1, max_length=200)
    sector: str = Field(default="", max_length=100)
    category: str = Field(default="", max_length=100)
    stockType: Literal["Dividend", "Normal", "Penny", "Small cap", ""] = ""
    mainBusiness: str = Field(default="", max_length=10000)
    investment: str = Field(default="", max_length=200)
    purchased: Literal["Continuous", "Yes", "No", "Need to buy", ""] = ""
    marketCapital: float | None = Field(default=None, strict=True, ge=0, le=9_007_199_254_740_991, allow_inf_nan=False)
    entryDate: date | None = None
    mp: float | None = Field(default=None, strict=True, ge=0, le=9_007_199_254_740_991, allow_inf_nan=False)
    monthlyQtyRange: int | None = Field(default=None, strict=True, ge=0, le=9_007_199_254_740_991)
    observation: str = Field(default="", max_length=10000)


class HoldingInvestmentInput(BaseModel):
    invested: bool = Field(strict=True)


HoldingQuantity = Annotated[int, Field(strict=True, gt=0, le=1_000_000_000)]


class HoldingTradeFields(BaseModel):
    holdingDate: date
    purchasePrice: float | None = Field(default=None, strict=True, ge=0, le=9_007_199_254_740_991, allow_inf_nan=False)
    unitPrice: float | None = Field(default=None, strict=True, ge=0, le=9_007_199_254_740_991, allow_inf_nan=False)
    totalInvested: float | None = Field(default=None, strict=True, ge=0, le=9_007_199_254_740_991, allow_inf_nan=False)
    orderType: Literal["Buy", "Sell"] = "Buy"
    requestId: str | None = Field(default=None, pattern=r"^client-[a-z0-9-]{1,80}$")


class HoldingPurchaseInput(HoldingTradeFields):
    quantity: HoldingQuantity


class HoldingInput(HoldingTradeFields, HoldingInvestmentInput):
    model_config = ConfigDict(str_strip_whitespace=True)

    stockName: str = Field(min_length=1, max_length=200)
    category: Literal["Monthly", "Penny", "Dividend", "Small Cap", "IPO Allotted"]
    quantity: HoldingQuantity | None = None

    @model_validator(mode="after")
    def require_quantity_for_purchase(self):
        if self.orderType == "Sell" and not self.invested:
            raise ValueError("Record the sale with Invested Status set to Yes.")
        if self.invested and self.quantity is None:
            raise ValueError("Enter a quantity for the order.")
        return self

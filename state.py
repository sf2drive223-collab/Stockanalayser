"""Request models and input validation for the trading API."""

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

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
    mainBusiness: str = Field(default="", max_length=10000)
    investment: str = Field(default="", max_length=200)
    purchased: Literal["Continuous", "Yes", "No", "Need to buy", ""] = ""
    marketCapital: float | None = Field(default=None, strict=True, ge=0, le=9_007_199_254_740_991, allow_inf_nan=False)
    entryDate: date | None = None
    mp: float | None = Field(default=None, strict=True, ge=0, le=9_007_199_254_740_991, allow_inf_nan=False)
    monthlyQtyRange: int | None = Field(default=None, strict=True, ge=0, le=9_007_199_254_740_991)
    observation: str = Field(default="", max_length=10000)

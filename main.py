"""FastAPI backend for Tradingapp purchase records."""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from hashlib import sha256
from typing import Annotated, Literal
from unicodedata import normalize
import os
import re
from uuid import uuid4
from asyncio import to_thread

from dotenv import load_dotenv
from bson import ObjectId
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Path, Query, status
from fastapi.encoders import jsonable_encoder
from fastapi.middleware.cors import CORSMiddleware
from pymongo import AsyncMongoClient, ReturnDocument
from pymongo.errors import DuplicateKeyError
from auth import current_account, require_admin, router as auth_router
from tools import break_even_price, calculate, purchase_value, stock_details, stock_query, stock_summary
from state import HoldingInput, HoldingInvestmentInput, HoldingPurchaseInput, IpoInput, ObservationInput, PurchaseInput, StockAnalysisInput, StockCategoryFilter, TradeInput
from portfolio import transactions, positions, valuation, total_invested
from upstox import market, MarketDataError
from sectors import enrich_sectors

load_dotenv()

MONGODB_URI = os.getenv("MONGODB_URI", "")
DATABASE_NAME = os.getenv("DATABASE_NAME", "").strip()
PURCHASES_COLLECTION = os.getenv("PURCHASES_COLLECTION", "").strip()

if not MONGODB_URI:
    raise RuntimeError("Set MONGODB_URI in the backend environment.")
if not DATABASE_NAME:
    raise RuntimeError("Set DATABASE_NAME in the backend environment.")
if not PURCHASES_COLLECTION:
    raise RuntimeError("Set PURCHASES_COLLECTION in the backend environment.")


@asynccontextmanager
async def lifespan(app: FastAPI):
    client = AsyncMongoClient(MONGODB_URI)
    await client.admin.command("ping")
    database = client[DATABASE_NAME]
    app.state.purchases = database[PURCHASES_COLLECTION]
    app.state.stock_analysis = database[f"{PURCHASES_COLLECTION}_stock_analysis"]
    app.state.holdings = database[f"{PURCHASES_COLLECTION}_holdings"]
    app.state.sessions = database[f"{PURCHASES_COLLECTION}_sessions"]
    try:
        await app.state.sessions.create_index("expiresAt", expireAfterSeconds=0)
        yield
    finally:
        await client.close()


app = FastAPI(title="Tradingapp API", version="1.0.0", lifespan=lifespan)
admin = APIRouter(dependencies=[Depends(require_admin)])
shared = APIRouter(dependencies=[Depends(current_account)])
cors_origins = [
    origin.strip()
    for origin in os.getenv("CORS_ORIGINS", "http://localhost:8081").split(",")
    if origin.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
)

def prepare_purchase(purchase: PurchaseInput) -> dict:
    document = purchase.model_dump(mode="json")
    document["totalAmount"] = purchase_value(purchase.quantity, purchase.buyPrice)
    return document


@app.get("/health")
async def health():
    return {"status": "ok"}


@admin.post("/calculate")
async def calculate_trade(trade: TradeInput):
    return {
        "buyValue": purchase_value(trade.quantity, trade.buyPrice),
        "result": calculate(trade.quantity, trade.buyPrice, trade.sellPrice, trade.type)
        if trade.sellPrice is not None else None,
        "breakEven": break_even_price(trade.quantity, trade.buyPrice, trade.type),
    }


@admin.get("/stock-suggestions")
async def stock_suggestions(q: str = Query(default="", max_length=200)):
    try:
        return {"suggestions": await to_thread(market.suggest, q.strip())}
    except MarketDataError as error:
        raise HTTPException(status_code=503, detail=str(error)) from None


@admin.post("/purchases/prepare")
async def prepare_local_purchase(purchase: PurchaseInput):
    # Validate and calculate a device record without writing anything to MongoDB.
    return {"id": str(uuid4()), **prepare_purchase(purchase)}


@admin.get("/purchases")
async def get_purchases(category: Literal["delivery", "intraday"] = "delivery"):
    # Records saved before categories were introduced are delivery purchases.
    query = {"category": category}
    if category == "delivery":
        query = {"$or": [{"category": "delivery"}, {"category": {"$exists": False}}]}
    cursor = app.state.purchases.find(query).sort("createdAt", -1)
    documents = await cursor.to_list(length=500)
    for document in documents:
        document["id"] = str(document.pop("_id"))
        document.pop("userId", None)
        document.pop("createdAt", None)
        document.setdefault("category", "delivery")
    return {"purchases": documents}


@admin.post("/purchases", status_code=status.HTTP_201_CREATED)
async def save_purchase(purchase: PurchaseInput):
    document = prepare_purchase(purchase)
    document["createdAt"] = datetime.now(timezone.utc)
    result = await app.state.purchases.insert_one(document)
    return {"id": str(result.inserted_id)}


@admin.get("/observations")
async def get_observations():
    cursor = app.state.purchases.find({"category": "observation"}).sort("createdAt", -1)
    documents = await cursor.to_list(length=None)
    for document in documents:
        document["id"] = str(document.pop("_id"))
        document.pop("createdAt", None)
    return {"observations": documents}


@admin.get("/stocks")
async def get_stocks(
    category: StockCategoryFilter = "all",
    search: Annotated[str, Query(max_length=200)] = "",
):
    projection = {"_id": 1, "stockName": 1, "symbol": 1, "category": 1, "sector": 1, "observationCategory": 1,
                  "transactionType": 1, "purchaseDate": 1, "quantity": 1}
    cursor = app.state.purchases.find(stock_query(category, search), projection).sort("createdAt", -1)
    documents = await cursor.to_list(length=None)
    stocks = [summary for document in documents if (summary := stock_summary(document)) is not None]
    stocks, sector_message = await to_thread(enrich_sectors, stocks)
    return {"stocks": stocks, "sectorMessage": sector_message}


@admin.get("/portfolio")
async def get_portfolio():
    # Portfolio totals always cover all saved cloud trades, independent of list filters.
    cursor = app.state.purchases.find({"$or": [
        {"category": {"$in": ["delivery", "intraday"]}}, {"category": {"$exists": False}},
    ]}, {"symbol": 1, "stockName": 1, "category": 1, "quantity": 1, "buyPrice": 1,
         "transactionType": 1, "purchaseDate": 1, "createdAt": 1}).sort("purchaseDate", 1)
    entries, issues = transactions(await cursor.to_list(length=None))
    unavailable = {"portfolioValue": None, "investedValue": None, "unrealizedPnl": None,
                   "realizedPnl": None, "totalPnl": None, "quoteAsOf": None, "totalInvested": None}
    if issues:
        return {**unavailable, "issues": issues}
    invested = total_invested(entries)
    unavailable["totalInvested"] = invested
    if not entries:
        return {**valuation({}, 0, {}), "totalInvested": invested}
    if not os.getenv("UPSTOX_ACCESS_TOKEN", "").strip():
        return {**unavailable, "issues": ["Live prices are not connected. Configure the Upstox token on the backend."]}
    try:
        instruments, issues = await to_thread(market.resolve, sorted({entry["name"] for entry in entries}))
        if issues:
            return {**unavailable, "issues": issues}
        holdings, realized = positions(entries, instruments)
        keys = sorted({key for (key, _), value in holdings.items() if value["quantity"]})
        try:
            quotes = await to_thread(market.fetch, keys) if keys else {}
        except MarketDataError as error:
            result = valuation(holdings, realized, {})
            result["issues"] = [str(error)]
            return {**result, "totalInvested": invested}
        return {**valuation(holdings, realized, quotes), "totalInvested": invested}
    except MarketDataError as error:
        return {**unavailable, "issues": [str(error)]}


@admin.get("/stocks/{stock_id}")
async def get_stock(stock_id: Annotated[str, Path(min_length=1, max_length=200)]):
    # Support normal MongoDB ObjectIds and imported records with string IDs.
    query = {"_id": {"$in": [ObjectId(stock_id), stock_id]}} if ObjectId.is_valid(stock_id) else {"_id": stock_id}
    document = await app.state.purchases.find_one(query)
    if document is None or stock_summary(document) is None:
        raise HTTPException(status_code=404, detail="Stock record not found.")
    return {"stock": jsonable_encoder(stock_details(document), custom_encoder={ObjectId: str})}


@admin.post("/observations", status_code=status.HTTP_201_CREATED)
async def save_observation(observation: ObservationInput):
    document = observation.model_dump(mode="json")
    document["category"] = "observation"
    document["createdAt"] = datetime.now(timezone.utc)
    result = await app.state.purchases.insert_one(document)
    return {"id": str(result.inserted_id), **observation.model_dump(mode="json"), "category": "observation"}


def observation_query(observation_id: str) -> dict:
    ids = [ObjectId(observation_id), observation_id] if ObjectId.is_valid(observation_id) else [observation_id]
    return {"_id": {"$in": ids}, "category": "observation"}


@admin.put("/observations/{observation_id}")
async def update_observation(
    observation_id: Annotated[str, Path(min_length=1, max_length=200)],
    observation: ObservationInput,
):
    fields = observation.model_dump(mode="json")
    result = await app.state.purchases.update_one(observation_query(observation_id), {"$set": fields})
    if not result.matched_count:
        raise HTTPException(status_code=404, detail="Observation not found.")
    return {"id": observation_id, **fields, "category": "observation"}


@admin.delete("/observations/{observation_id}")
async def delete_observation(observation_id: Annotated[str, Path(min_length=1, max_length=200)]):
    result = await app.state.purchases.delete_one(observation_query(observation_id))
    if not result.deleted_count:
        raise HTTPException(status_code=404, detail="Observation not found.")
    return {"id": observation_id, "deleted": True}


def serialize_ipo(document: dict) -> dict:
    record = {key: value for key, value in document.items() if key not in {"_id", "createdAt"}}
    amount = record.get("minimumInvestment")
    if isinstance(amount, str):
        cleaned = re.sub(r"^(?:₹|INR|Rs\.?)\s*", "", amount.strip(), flags=re.IGNORECASE)
        if not amount.strip():
            record["minimumInvestment"] = None
        elif re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,2}(?:,[0-9]{2})+,[0-9]{3})(?:\.0+)?", cleaned):
            digits = cleaned.split(".")[0].replace(",", "").lstrip("0") or "0"
            if len(digits) <= 16 and int(digits) <= 9_007_199_254_740_991:
                record["minimumInvestment"] = int(digits)
    return {**record, "id": str(document["_id"])}


@shared.get("/ipos")
async def get_ipos():
    cursor = app.state.purchases.find({"category": "IPO"}).sort("createdAt", -1)
    documents = await cursor.to_list(length=None)
    return {"ipos": [serialize_ipo(document) for document in documents]}


@admin.post("/ipos", status_code=status.HTTP_201_CREATED)
async def save_ipo(ipo: IpoInput):
    fields = ipo.model_dump(mode="json")
    document = {**fields, "category": "IPO", "createdAt": datetime.now(timezone.utc)}
    result = await app.state.purchases.insert_one(document)
    return {"id": str(result.inserted_id), **fields, "category": "IPO"}


@admin.put("/ipos/{ipo_id}")
async def update_ipo(ipo_id: Annotated[str, Path(min_length=1, max_length=200)], ipo: IpoInput):
    ids = [ObjectId(ipo_id), ipo_id] if ObjectId.is_valid(ipo_id) else [ipo_id]
    fields = ipo.model_dump(mode="json")
    if "minimumInvestment" not in ipo.model_fields_set:
        fields.pop("minimumInvestment")
    document = await app.state.purchases.find_one_and_update(
        {"_id": {"$in": ids}, "category": "IPO"}, {"$set": fields}, return_document=ReturnDocument.AFTER,
    )
    if document is None:
        raise HTTPException(status_code=404, detail="IPO record not found.")
    return serialize_ipo(document)


def serialize_stock_analysis(document: dict) -> dict:
    return {
        **{key: value for key, value in document.items() if key not in {"_id", "createdAt"}},
        "id": str(document["_id"]),
    }


@shared.get("/stock-analysis")
async def get_stock_analysis():
    cursor = app.state.stock_analysis.find({}, {"createdAt": 0}).sort("createdAt", -1)
    documents = await cursor.to_list(length=None)
    return {"entries": [serialize_stock_analysis(document) for document in documents]}


@admin.post("/stock-analysis", status_code=status.HTTP_201_CREATED)
async def save_stock_analysis(analysis: StockAnalysisInput):
    fields = analysis.model_dump(mode="json")
    document = {**fields, "createdAt": datetime.now(timezone.utc)}
    result = await app.state.stock_analysis.insert_one(document)
    return {"id": str(result.inserted_id), **fields}


@admin.put("/stock-analysis/{entry_id}")
async def update_stock_analysis(entry_id: Annotated[str, Path(min_length=1, max_length=200)], analysis: StockAnalysisInput):
    ids = [ObjectId(entry_id), entry_id] if ObjectId.is_valid(entry_id) else [entry_id]
    fields = analysis.model_dump(mode="json")
    for key in ("purchased", "stockType", "marketCapital", "mp", "monthlyQtyRange"):
        if key not in analysis.model_fields_set:
            fields.pop(key)
    document = await app.state.stock_analysis.find_one_and_update(
        {"_id": {"$in": ids}}, {"$set": fields}, return_document=ReturnDocument.AFTER,
    )
    if document is None:
        raise HTTPException(status_code=404, detail="Stock analysis entry not found.")
    return serialize_stock_analysis(document)


def holding_purchase_history(document: dict) -> list[dict]:
    if "purchaseHistory" in document:
        return document["purchaseHistory"]
    if document.get("invested") is True and document.get("quantity") is not None:
        # The original holding represented one purchase before history was introduced.
        return [{
            "holdingDate": document["holdingDate"],
            "quantity": document["quantity"],
            "purchasePrice": document.get("purchasePrice"),
            "unitPrice": document.get("unitPrice"),
            "totalInvested": document.get("totalInvested"),
        }]
    return []


def purchase_id(entry: dict, index: int) -> str:
    return entry.get("purchaseId") or f"legacy-{index}"


def serialize_holding(document: dict) -> dict:
    return {
        **{key: value for key, value in document.items() if key not in {"_id", "createdAt"}},
        "id": str(document["_id"]),
        "purchaseHistory": [
            {**entry, "purchaseId": purchase_id(entry, index)}
            for index, entry in enumerate(holding_purchase_history(document))
        ],
    }


@shared.get("/holdings")
async def get_holdings():
    cursor = app.state.holdings.find({}, {"createdAt": 0}).sort([("holdingDate", -1), ("createdAt", -1), ("_id", 1)])
    return {"holdings": [serialize_holding(document) for document in await cursor.to_list(length=None)]}


@admin.post("/holdings", status_code=status.HTTP_201_CREATED)
async def save_holding(holding: HoldingInput):
    fields = holding.model_dump(mode="json", exclude={"requestId"})
    fields["stockName"] = " ".join(holding.stockName.split())
    stock_key = " ".join(normalize("NFKC", holding.stockName).casefold().split())
    holding_id = sha256(f"{holding.category}:{stock_key}".encode()).hexdigest()
    document = {"_id": holding_id, **fields, "createdAt": datetime.now(timezone.utc)}
    if holding.invested and (holding.requestId or holding.orderType == "Sell"
                             or holding.unitPrice is not None or holding.totalInvested is not None):
        document["purchaseHistory"] = [{
            "holdingDate": fields["holdingDate"], "quantity": holding.quantity,
            "purchasePrice": holding.purchasePrice, "unitPrice": holding.unitPrice,
            "totalInvested": holding.totalInvested, "orderType": holding.orderType,
            "purchaseId": holding.requestId or uuid4().hex,
        }]
    try:
        await app.state.holdings.insert_one(document)
    except DuplicateKeyError:
        if holding.invested and holding.quantity is not None:
            return await record_holding_purchase(holding_id, HoldingPurchaseInput(
                holdingDate=holding.holdingDate, quantity=holding.quantity,
                purchasePrice=holding.purchasePrice, unitPrice=holding.unitPrice, totalInvested=holding.totalInvested,
                orderType=holding.orderType, requestId=holding.requestId,
            ))
        raise HTTPException(status_code=409, detail="This stock is already in that category.") from None
    return serialize_holding(document)


@admin.put("/holdings/{holding_id}/invested")
async def update_holding_investment(
    holding_id: Annotated[str, Path(pattern=r"^[0-9a-f]{64}$")],
    update: HoldingInvestmentInput,
):
    collection = app.state.holdings
    query = {"_id": holding_id}
    if update.invested:
        query["$or"] = [{"quantity": {"$gt": 0}}, {"purchaseHistory.0": {"$exists": True}}]
    document = await collection.find_one_and_update(
        query, {"$set": {"invested": update.invested}}, return_document=ReturnDocument.AFTER,
    )
    if document is None:
        if update.invested and await collection.find_one({"_id": holding_id}, {"_id": 1}) is not None:
            raise HTTPException(status_code=422, detail="Record a purchase with its quantity to mark this holding as invested.")
        raise HTTPException(status_code=404, detail="Holding not found.")
    return serialize_holding(document)


@admin.post("/holdings/{holding_id}/purchases", status_code=status.HTTP_201_CREATED)
async def record_holding_purchase(
    holding_id: Annotated[str, Path(pattern=r"^[0-9a-f]{64}$")],
    purchase: HoldingPurchaseInput,
):
    collection = app.state.holdings
    holding = await collection.find_one({"_id": holding_id})
    if holding is None:
        raise HTTPException(status_code=404, detail="Holding not found.")
    history = holding_purchase_history(holding)
    entry = purchase.model_dump(mode="json", exclude={"requestId"})

    def matches_order(item: dict) -> bool:
        existing_fields = {"orderType": "Buy", **item}
        return all(existing_fields.get(key) == value for key, value in entry.items())

    if purchase.requestId:
        existing = next((item for item in history if item.get("purchaseId") == purchase.requestId), None)
        if existing is not None:
            if matches_order(existing):
                return serialize_holding(holding)
            raise HTTPException(status_code=409, detail="This purchase was already saved. Refresh to see it.")
    elif any(matches_order(item) for item in history):
        return serialize_holding(holding)
    entry["purchaseId"] = purchase.requestId or uuid4().hex
    return await save_holding_history(holding, history, [*history, entry])


async def save_holding_history(holding: dict, history: list[dict], updated_history: list[dict]):
    query = {"_id": holding["_id"]}
    if "purchaseHistory" in holding:
        query["purchaseHistory"] = history
    else:
        query.update({"purchaseHistory": {"$exists": False}, "invested": holding["invested"]})
    updated = await app.state.holdings.find_one_and_update(
        query, {"$set": {"purchaseHistory": updated_history, "invested": bool(updated_history)}},
        return_document=ReturnDocument.AFTER,
    )
    if updated is None:
        raise HTTPException(status_code=409, detail="This holding changed. Refresh and try again.")
    return serialize_holding(updated)


async def find_holding_purchase(holding_id: str, purchase_ref: str) -> tuple[dict, list[dict], int]:
    holding = await app.state.holdings.find_one({"_id": holding_id})
    if holding is None:
        raise HTTPException(status_code=404, detail="Holding not found.")
    history = holding_purchase_history(holding)
    matches = [index for index, item in enumerate(history) if purchase_id(item, index) == purchase_ref]
    if not matches:
        # Older builds use the date as the reference.
        matches = [index for index, item in enumerate(history) if item["holdingDate"] == purchase_ref]
    if not matches:
        raise HTTPException(status_code=404, detail="Purchase not found.")
    if len(matches) > 1:
        raise HTTPException(status_code=409, detail="Several purchases share this date. Update the app and select a purchase.")
    return holding, history, matches[0]


@admin.put("/holdings/{holding_id}/purchases/{purchase_ref}")
async def edit_holding_purchase(
    holding_id: Annotated[str, Path(pattern=r"^[0-9a-f]{64}$")],
    purchase_ref: Annotated[str, Path(min_length=1, max_length=90)],
    purchase: HoldingPurchaseInput,
):
    holding, history, index = await find_holding_purchase(holding_id, purchase_ref)
    updated_history = list(history)
    updated_history[index] = {
        **purchase.model_dump(mode="json", exclude={"requestId"}),
        **{key: history[index].get(key) for key in ("unitPrice", "totalInvested") if key not in purchase.model_fields_set},
        # Older apps send no order type when editing a purchase.
        "orderType": purchase.orderType if "orderType" in purchase.model_fields_set else history[index].get("orderType", "Buy"),
        "purchaseId": purchase_id(history[index], index),
    }
    return await save_holding_history(holding, history, updated_history)


@admin.delete("/holdings/{holding_id}/purchases/{purchase_ref}")
async def delete_holding_purchase(
    holding_id: Annotated[str, Path(pattern=r"^[0-9a-f]{64}$")],
    purchase_ref: Annotated[str, Path(min_length=1, max_length=90)],
):
    holding, history, index = await find_holding_purchase(holding_id, purchase_ref)
    # Keep references to older purchases stable when their positions change.
    updated_history = [
        {**entry, "purchaseId": purchase_id(entry, position)}
        for position, entry in enumerate(history)
        if position != index
    ]
    return await save_holding_history(holding, history, updated_history)


app.include_router(auth_router)
app.include_router(admin)
app.include_router(shared)

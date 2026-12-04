"""Validate holdings, duplicate keys, and status updates."""

import os
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.setdefault("MONGODB_URI", "mongodb://localhost:27017")
os.environ.setdefault("DATABASE_NAME", "test")
os.environ.setdefault("PURCHASES_COLLECTION", "records")

from fastapi import HTTPException
from pydantic import ValidationError
from pymongo.errors import DuplicateKeyError

from main import (
    app, delete_holding_purchase, edit_holding_purchase, get_holdings, record_holding_purchase,
    save_holding, update_holding_investment,
)
from state import HoldingInput, HoldingInvestmentInput, HoldingPurchaseInput


class HoldingsTests(unittest.IsolatedAsyncioTestCase):
    async def test_delete_targets_one_purchase_with_same_date_and_preserves_remaining_ids(self):
        history = [
            {"holdingDate": "2026-12-01", "quantity": 7, "purchasePrice": 100.0},
            {"holdingDate": "2026-12-01", "quantity": 4, "purchasePrice": 110.0},
        ]
        original = {"_id": "a" * 64, "invested": True, "purchaseHistory": history}
        collection = MagicMock()
        collection.find_one = AsyncMock(return_value=original)

        async def update(query, change, **options):
            updated = {**original, **change["$set"]}
            collection.find_one.return_value = updated
            return updated

        collection.find_one_and_update = AsyncMock(side_effect=update)
        with patch.object(app.state, "holdings", collection, create=True):
            with self.assertRaises(HTTPException) as ambiguous:
                await delete_holding_purchase(original["_id"], "2026-12-01")
            self.assertEqual(ambiguous.exception.status_code, 409)
            updated = await delete_holding_purchase(original["_id"], "legacy-0")
            self.assertEqual(updated["purchaseHistory"], [{**history[1], "purchaseId": "legacy-1"}])
            self.assertTrue(updated["invested"])
            with self.assertRaises(HTTPException) as deleted:
                await delete_holding_purchase(original["_id"], "legacy-0")
            self.assertEqual(deleted.exception.status_code, 404)
        collection.find_one_and_update.assert_awaited_once()
        self.assertEqual(collection.find_one_and_update.call_args.args[0], {
            "_id": original["_id"], "purchaseHistory": history,
        })

    async def test_delete_last_legacy_purchase_keeps_holding_with_empty_history(self):
        original = {"_id": "a" * 64, "stockName": "Example", "category": "Monthly",
                    "holdingDate": "2026-12-01", "quantity": 7, "invested": True}
        collection = MagicMock()
        collection.find_one = AsyncMock(return_value=original)
        collection.find_one_and_update = AsyncMock(return_value={
            **original, "purchaseHistory": [], "invested": False,
        })
        with patch.object(app.state, "holdings", collection, create=True):
            updated = await delete_holding_purchase(original["_id"], "legacy-0")
        query, change = collection.find_one_and_update.call_args.args
        self.assertEqual(query, {"_id": original["_id"], "invested": True, "purchaseHistory": {"$exists": False}})
        self.assertEqual(change, {"$set": {"purchaseHistory": [], "invested": False}})
        self.assertEqual(updated["purchaseHistory"], [])
        self.assertFalse(updated["invested"])
        self.assertEqual(updated["stockName"], original["stockName"])

    async def test_edit_legacy_purchase_and_distinguish_same_day_purchases(self):
        original = {"_id": "a" * 64, "stockName": "Example", "category": "Monthly",
                    "holdingDate": "2026-12-01", "quantity": 7, "invested": True}
        collection = MagicMock()
        collection.find_one = AsyncMock(return_value=original)

        async def update(query, change, **options):
            return {**original, **change["$set"]}

        collection.find_one_and_update = AsyncMock(side_effect=update)
        with patch.object(app.state, "holdings", collection, create=True):
            correction = HoldingPurchaseInput(holdingDate="2026-12-02", quantity=8, purchasePrice=120.55)
            updated = await edit_holding_purchase(original["_id"], "2026-12-01", correction)
            expected = {**correction.model_dump(mode="json", exclude={"requestId"}), "purchaseId": "legacy-0"}
            self.assertEqual(updated["purchaseHistory"], [expected])
            self.assertEqual(updated["quantity"], 7)
            another = {"holdingDate": "2026-12-02", "quantity": 4, "purchasePrice": None, "purchaseId": "other"}
            collection.find_one.return_value = {**original, "purchaseHistory": [expected, another]}
            moved = await edit_holding_purchase(original["_id"], "legacy-0",
                                               HoldingPurchaseInput(holdingDate="2026-12-02", quantity=9))
            self.assertEqual(moved["purchaseHistory"][0]["purchaseId"], "legacy-0")
            self.assertEqual(moved["purchaseHistory"][0]["quantity"], 9)
            self.assertEqual(moved["purchaseHistory"][1], another)
            with self.assertRaises(HTTPException) as error:
                await edit_holding_purchase(original["_id"], "2026-12-02",
                                            HoldingPurchaseInput(holdingDate="2027-01-10", quantity=8))
            self.assertEqual(error.exception.status_code, 409)
            self.assertEqual(collection.find_one_and_update.await_count, 2)

    async def test_add_stock_records_a_backdated_purchase_for_existing_plan(self):
        draft = HoldingInput(stockName="ICICI Prudential Gold ETF", category="Monthly", holdingDate="2026-11-30",
                             quantity=24, unitPrice=106.55, totalInvested=2580.20,
                             invested=True, requestId="client-test")
        collection = MagicMock()
        collection.insert_one = AsyncMock(side_effect=DuplicateKeyError("duplicate"))

        async def find(query):
            return {"_id": query["_id"], "stockName": draft.stockName, "category": "Monthly",
                    "holdingDate": "2026-12-01", "quantity": None, "invested": False}

        async def update(query, changes, **options):
            return {**await find(query), **changes["$set"]}

        collection.find_one = AsyncMock(side_effect=find)
        collection.find_one_and_update = AsyncMock(side_effect=update)
        with patch.object(app.state, "holdings", collection, create=True):
            saved = await save_holding(draft)
        self.assertEqual(saved["holdingDate"], "2026-12-01")
        self.assertEqual(saved["purchaseHistory"], [{
            "holdingDate": "2026-11-30", "quantity": 24, "purchasePrice": None,
            "unitPrice": 106.55, "totalInvested": 2580.20,
            "orderType": "Buy", "purchaseId": "client-test",
        }])
        self.assertEqual(collection.find_one_and_update.call_args.args[0]["_id"], saved["id"])

    async def test_sale_is_separate_from_matching_legacy_buy_and_preserved_by_older_edits(self):
        original = {
            "_id": "a" * 64, "stockName": "Example", "category": "IPO Allotted",
            "holdingDate": "2026-12-02", "quantity": 5, "purchasePrice": 12.50, "invested": True,
        }
        collection = MagicMock()
        collection.find_one = AsyncMock(return_value=original)

        async def update(query, changes, **options):
            updated = {**original, **changes["$set"]}
            collection.find_one.return_value = updated
            return updated

        collection.find_one_and_update = AsyncMock(side_effect=update)
        with patch.object(app.state, "holdings", collection, create=True):
            buy = HoldingPurchaseInput(holdingDate="2026-12-02", quantity=5, purchasePrice=12.50)
            same_buy = await record_holding_purchase(original["_id"], buy)
            self.assertEqual(len(same_buy["purchaseHistory"]), 1)
            collection.find_one_and_update.assert_not_awaited()

            sale = HoldingPurchaseInput(holdingDate="2026-12-02", quantity=5, purchasePrice=12.50, orderType="Sell")
            saved = await record_holding_purchase(original["_id"], sale)
            self.assertEqual(len(saved["purchaseHistory"]), 2)
            sale_entry = saved["purchaseHistory"][1]
            self.assertEqual(sale_entry["orderType"], "Sell")
            self.assertEqual(await record_holding_purchase(original["_id"], sale), saved)
            older_edit = HoldingPurchaseInput(holdingDate="2026-12-02", quantity=3)
            updated = await edit_holding_purchase(original["_id"], sale_entry["purchaseId"], older_edit)
            self.assertEqual(updated["purchaseHistory"][1]["orderType"], "Sell")
            self.assertEqual(updated["purchaseHistory"][1]["quantity"], 3)

    async def test_duplicates_and_status_updates(self):
        documents = {}

        async def insert(document):
            if document["_id"] in documents:
                raise DuplicateKeyError("duplicate")
            documents[document["_id"]] = document

        async def update(query, change, **options):
            document = documents.get(query["_id"])
            if document and "$or" in query and not (document.get("quantity") or document.get("purchaseHistory")):
                return None
            if document:
                document.update(change["$set"])
            return document

        holdings = MagicMock()
        holdings.insert_one = AsyncMock(side_effect=insert)
        holdings.find_one = AsyncMock(side_effect=lambda query, *args: documents.get(query["_id"]))
        holdings.find_one_and_update = AsyncMock(side_effect=update)
        holdings.find.return_value.sort.return_value.to_list = AsyncMock(side_effect=lambda **kwargs: list(documents.values()))
        fields = {"stockName": "Bharat Electronics", "holdingDate": "2026-11-10", "category": "Monthly",
                  "quantity": 5, "purchasePrice": 411.03, "invested": False}
        with patch.object(app.state, "holdings", holdings, create=True):
            saved = await save_holding(HoldingInput(**fields))
            self.assertEqual(saved["quantity"], 5)
            self.assertEqual(saved["purchasePrice"], 411.03)
            duplicate = HoldingInput(**{**fields, "stockName": "  BHARAT   electronics ", "quantity": 8})
            with self.assertRaises(HTTPException) as error:
                await save_holding(duplicate)
            self.assertEqual(error.exception.status_code, 409)

            other_category = await save_holding(HoldingInput(**{**fields, "category": "Dividend"}))
            self.assertNotEqual(saved["id"], other_category["id"])
            updated = await update_holding_investment(saved["id"], HoldingInvestmentInput(invested=True))
            self.assertIs(updated["invested"], True)
            self.assertEqual(updated["quantity"], saved["quantity"])
            self.assertEqual(updated["purchasePrice"], saved["purchasePrice"])
            listed = (await get_holdings())["holdings"]
            self.assertIn(updated, listed)
            self.assertIn(other_category, listed)
            self.assertNotIn("createdAt", updated)
            with self.assertRaises(HTTPException) as error:
                await update_holding_investment("0" * 64, HoldingInvestmentInput(invested=True))
            self.assertEqual(error.exception.status_code, 404)

            planned = await save_holding(HoldingInput(**{**fields, "stockName": "Planned", "quantity": None}))
            self.assertIsNone(planned["quantity"])
            self.assertEqual(planned["purchaseHistory"], [])
            with self.assertRaises(HTTPException) as error:
                await update_holding_investment(planned["id"], HoldingInvestmentInput(invested=True))
            self.assertEqual(error.exception.status_code, 422)

    def test_rejects_non_boolean_status_and_invalid_quantities(self):
        fields = {"stockName": "NMDC", "holdingDate": "2026-11-18", "category": "Penny",
                  "quantity": 1, "invested": False}
        self.assertIsNone(HoldingInput(**fields).purchasePrice)
        with self.assertRaises(ValidationError):
            HoldingInput(**{**fields, "invested": True, "quantity": None})
        for field, value in (
            ("invested", "Yes"), ("invested", 0), ("quantity", 0), ("quantity", 1.5), ("quantity", "1"),
            ("purchasePrice", -1), ("purchasePrice", "411.03"), ("purchasePrice", float("inf")),
        ):
            with self.subTest(field=field, value=value), self.assertRaises(ValidationError):
                HoldingInput(**{**fields, field: value})

    async def test_repeat_purchases_and_retry_preserve_legacy_history(self):
        original = {
            "_id": "a" * 64, "stockName": "Example", "category": "Monthly",
            "holdingDate": "2026-11-10", "quantity": 3, "invested": True,
        }
        collection = MagicMock()
        collection.find_one = AsyncMock(return_value=original)

        async def update(query, changes, **options):
            updated = {**original, **changes["$set"]}
            collection.find_one.return_value = updated
            return updated

        collection.find_one_and_update = AsyncMock(side_effect=update)
        december = HoldingPurchaseInput(holdingDate="2026-12-01", quantity=5, purchasePrice=12.50, requestId="client-first")
        with patch.object(app.state, "holdings", collection, create=True):
            updated = await record_holding_purchase(original["_id"], december)
            self.assertEqual([purchase["quantity"] for purchase in updated["purchaseHistory"]], [3, 5])
            self.assertEqual(updated["purchaseHistory"][1]["purchasePrice"], 12.50)
            self.assertEqual(updated["quantity"], 3)
            self.assertEqual(collection.find_one_and_update.call_args.args[0],
                             {"_id": original["_id"], "purchaseHistory": {"$exists": False}, "invested": True})
            self.assertEqual(await record_holding_purchase(original["_id"], december), updated)
            collection.find_one_and_update.assert_awaited_once()

            same_day = december.model_copy(update={"requestId": "client-second"})
            updated = await record_holding_purchase(original["_id"], same_day)
            self.assertEqual([purchase["purchaseId"] for purchase in updated["purchaseHistory"]],
                             ["legacy-0", "client-first", "client-second"])
            self.assertEqual([purchase["quantity"] for purchase in updated["purchaseHistory"]], [3, 5, 5])

            january = HoldingPurchaseInput(holdingDate="2027-01-01", quantity=2)
            updated = await record_holding_purchase(original["_id"], january)
            self.assertEqual([purchase["quantity"] for purchase in updated["purchaseHistory"]], [3, 5, 5, 2])

            collection.find_one.return_value = {**original, "category": "Penny"}
            updated = await record_holding_purchase(original["_id"], january)
            self.assertEqual([purchase["quantity"] for purchase in updated["purchaseHistory"]], [3, 2])

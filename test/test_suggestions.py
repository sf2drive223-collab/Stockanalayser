"""Catalog search behavior without network or database connections."""
import os
import io
import json
import unittest
from urllib.error import HTTPError
from unittest.mock import patch

os.environ.setdefault("MONGODB_URI", "mongodb://localhost:27017")
os.environ.setdefault("DATABASE_NAME", "test")
os.environ.setdefault("PURCHASES_COLLECTION", "records")

from fastapi import HTTPException
import main
from upstox import MarketDataError, UpstoxQuotes


def equity(symbol, name, key="key", exchange="NSE", kind="EQ"):
    return dict(trading_symbol=symbol, name=name, instrument_key=key,
                segment=f"{exchange}_EQ", instrument_type=kind)


class SuggestionTests(unittest.TestCase):
    def test_short_queries_do_not_download_catalog(self):
        market = UpstoxQuotes()
        with patch.object(market, "_json") as download:
            self.assertEqual(market.suggest("tc"), [])
            self.assertEqual(market.suggest("BSE:ab"), [])
            self.assertEqual(market.suggest("..."), [])
            download.assert_not_called()

    def test_company_and_symbol_search_ranking_and_cache(self):
        market = UpstoxQuotes()
        data = [equity("ATCS", "Another company", "a"),
                equity("TCS", "Tata Consultancy Services", "b"),
                equity("TCSFUT", "Future", "c", kind="FUT")]
        with patch.object(market, "_json", return_value=data) as download:
            self.assertEqual([i["symbol"] for i in market.suggest("tcs")], ["TCS", "ATCS"])
            self.assertEqual(market.suggest("consultancy")[0]["symbol"], "TCS")
            self.assertEqual(market.suggest("unknown"), [])
            self.assertEqual(len(market.suggest("tcs", limit=1)), 1)
            download.assert_called_once()
            self.assertEqual(market.resolve(["TCS"]), ({"TCS": "b"}, []))

    def test_explicit_bse_search_and_deduplication(self):
        market = UpstoxQuotes()
        row = equity("TCS", "Tata Consultancy Services", exchange="BSE")
        with patch.object(market, "_json", return_value=[row, row]) as download:
            self.assertEqual(len(market.suggest("bse:TCS")), 1)
            self.assertEqual(market.suggest("BSE:TCS")[0]["exchange"], "BSE")
            self.assertIn("/BSE.json.gz", download.call_args.args[0])


class EndpointTests(unittest.IsolatedAsyncioTestCase):
    async def test_returns_results(self):
        with patch.object(main.market, "suggest", return_value=[]) as suggest:
            self.assertEqual(await main.stock_suggestions(" tat "), {"suggestions": []})
            suggest.assert_called_once_with("tat")

    async def test_provider_failure_is_retryable(self):
        with patch.object(main.market, "suggest", side_effect=MarketDataError("Retry shortly.")):
            with self.assertRaises(HTTPException) as error:
                await main.stock_suggestions("tata")
            self.assertEqual(error.exception.status_code, 503)


class ProviderErrorTests(unittest.TestCase):
    def test_cloudflare_block_is_not_reported_as_invalid_token(self):
        response = io.BytesIO(json.dumps({"cloudflare_error": True, "error_code": 1010}).encode())
        with patch("upstox.urlopen", side_effect=HTTPError("url", 403, "Forbidden", {}, response)):
            with self.assertRaisesRegex(MarketDataError, "Cloudflare access denied"):
                UpstoxQuotes()._json("https://api.upstox.com/v2/fundamentals/INE002A01018/profile", "test-token")

    def test_permission_error_does_not_claim_token_is_invalid(self):
        with patch("upstox.urlopen", side_effect=HTTPError("url", 403, "Forbidden", {}, io.BytesIO(b'{}'))):
            with self.assertRaisesRegex(MarketDataError, "denied access to this API"):
                UpstoxQuotes()._json("https://api.upstox.com/v2/fundamentals/INE002A01018/profile", "test-token")


"""Exercise authorization at the ASGI boundary with in-memory sessions."""

from datetime import datetime, timezone
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.setdefault("MONGODB_URI", "mongodb://localhost:27017")
os.environ.setdefault("DATABASE_NAME", "test")
os.environ.setdefault("PURCHASES_COLLECTION", "records")

from auth import fingerprint, login_attempts
from main import app


async def request(method, path, body=None, token=None):
    headers = [(b"content-type", b"application/json")]
    if token:
        headers.append((b"authorization", f"Bearer {token}".encode()))
    messages = []

    async def receive():
        return {"type": "http.request", "body": json.dumps(body).encode(), "more_body": False}

    async def send(message):
        messages.append(message)

    await app({
        "type": "http", "method": method, "path": path, "headers": headers, "query_string": b"",
        "client": ("127.0.0.1", 12345),
    }, receive, send)
    data = messages[1]["body"]
    return messages[0]["status"], json.loads(data) if data else None


class AuthTests(unittest.IsolatedAsyncioTestCase):
    async def test_guest_reads_admin_writes_and_logout_revokes(self):
        login_attempts.clear()
        self.addCleanup(login_attempts.clear)
        sessions = {}

        async def insert(document):
            sessions[document["_id"]] = document

        async def find(query):
            document = sessions.get(query["_id"])
            if document and document["expiresAt"] > query["expiresAt"]["$gt"]:
                return document
            return None

        async def delete(query):
            sessions.pop(query["_id"], None)

        session_collection = SimpleNamespace(insert_one=insert, find_one=find, delete_one=delete)
        records = MagicMock()
        records.find.return_value.sort.return_value.to_list = AsyncMock(return_value=[])
        records.insert_one = AsyncMock(return_value=SimpleNamespace(inserted_id="new-record"))
        records.find_one_and_update = AsyncMock(return_value={"_id": "id", "stockName": "Example"})
        with patch.object(app.state, "sessions", session_collection, create=True), \
                patch.object(app.state, "holdings", records, create=True), \
                patch.object(app.state, "purchases", records, create=True), patch.object(app.state, "stock_analysis", records, create=True):
            self.assertEqual((await request("GET", "/health"))[0], 200)
            self.assertEqual((await request("GET", "/ipos"))[0], 401)
            self.assertEqual((await request("GET", "/stock-analysis"))[0], 401)
            self.assertEqual((await request("POST", "/auth/login", {"username": "unknown"}))[0], 401)
            code, guest = await request("POST", "/auth/login", {"username": "guest005", "role": "admin"})
            self.assertEqual(code, 200)
            self.assertEqual(guest["account"], {"username": "guest005", "role": "viewer"})
            guest_token = guest["token"]
            self.assertIn(fingerprint(guest_token), sessions)
            self.assertNotIn(guest_token, sessions)
            for path in ("/ipos", "/stock-analysis", "/holdings"):
                self.assertEqual((await request("GET", path, token=guest_token))[0], 200)
            self.assertEqual((await request("GET", "/purchases", token=guest_token))[0], 403)
            for method, path in (
                ("POST", "/ipos"), ("PUT", "/ipos/id"), ("POST", "/stock-analysis"), ("PUT", "/stock-analysis/id"),
                ("POST", "/purchases"), ("POST", "/observations"), ("PUT", "/observations/id"), ("DELETE", "/observations/id"),
                ("POST", "/holdings"), ("PUT", f"/holdings/{'0' * 64}/invested"),
                ("POST", f"/holdings/{'0' * 64}/purchases"),
                ("PUT", f"/holdings/{'0' * 64}/purchases/2026-12-01"),
                ("DELETE", f"/holdings/{'0' * 64}/purchases/legacy-0"),
            ):
                self.assertEqual((await request(method, path, {}, guest_token))[0], 403, path)
            records.insert_one.assert_not_awaited()
            records.find_one_and_update.assert_not_awaited()

            code, admin = await request("POST", "/auth/login", {"username": "pradeep003"})
            self.assertEqual(code, 200)
            self.assertEqual(admin["account"]["role"], "admin")
            admin_token = admin["token"]
            self.assertEqual((await request("POST", "/ipos", {"ipoName": "Example"}, admin_token))[0], 201)
            self.assertEqual((await request("PUT", "/stock-analysis/id", {"stockName": "Example"}, admin_token))[0], 200)
            self.assertEqual((await request("POST", "/auth/logout", token=guest_token))[0], 204)
            self.assertEqual((await request("GET", "/ipos", token=guest_token))[0], 401)
            sessions[fingerprint(admin_token)]["expiresAt"] = datetime.now(timezone.utc)
            self.assertEqual((await request("GET", "/ipos", token=admin_token))[0], 401)

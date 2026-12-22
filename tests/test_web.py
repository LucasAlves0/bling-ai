"""Arquivos da interface servidos pelo FastAPI."""

import re
import unittest

import httpx
from isolation import block_external_access

from app.main import app
from app.web import STATIC_DIR

block_external_access()


class WebInterfaceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000")
        self.addAsyncCleanup(self.http.aclose)

    async def test_page_and_its_files_are_served(self):
        page = await self.http.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("script-src 'self'", page.headers["content-security-policy"])
        paths = re.findall(r'(?:src|href)="([^"]+)"', page.text)
        self.assertIn("/static/app.js", paths)
        for path in [*paths, "/static/session.js"]:
            response = await self.http.get(path)
            self.assertEqual(response.status_code, 200, path)
            if path.endswith(".js"):
                self.assertTrue(response.headers["content-type"].startswith("text/javascript"))

    async def test_only_static_files_are_exposed(self):
        for path in ("/static/../config.py", "/static/%2e%2e/config.py", "/static/..%5cconfig.py", "/.env"):
            self.assertEqual((await self.http.get(path)).status_code, 404, path)

    def test_browser_code_has_no_credentials_or_provider_calls(self):
        for file in STATIC_DIR.glob("*.*"):
            text = file.read_text(encoding="utf-8")
            forbidden = r"(?i)api[_-]?key|bearer|access_token|mcp\.bling|api\.openai|innerHTML"
            self.assertNotRegex(text, forbidden, file.name)


if __name__ == "__main__":
    unittest.main()

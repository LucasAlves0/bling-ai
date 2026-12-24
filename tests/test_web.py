"""Arquivos da interface servidos pelo FastAPI."""

import re
import unittest

from app_support import client
from isolation import block_external_access

from app.access import passwords
from app.routers.invitations import FirstAccess
from app.web import STATIC_DIR

block_external_access()


class WebInterfaceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.http = client()
        self.addAsyncCleanup(self.http.aclose)

    async def test_page_and_its_files_are_served(self):
        page = await self.http.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("script-src 'self'", page.headers["content-security-policy"])
        paths = re.findall(r'(?:src|href)="([^"]+)"', page.text)
        self.assertIn("/static/app.js", paths)
        modules = {f"/static/{name}.js" for name in ("auth", "auth-view", "http", "sales", "sales-view", "ui")}
        for path in sorted({*paths, *modules}):
            response = await self.http.get(path)
            self.assertEqual(response.status_code, 200, path)
            if path.endswith(".js"):
                self.assertTrue(response.headers["content-type"].startswith("text/javascript"))

    async def test_invitation_page_is_self_contained_and_not_stored(self):
        page = await self.http.get("/convite")
        self.assertEqual((page.status_code, page.headers["cache-control"]), (200, "no-store"))
        self.assertEqual(page.headers["referrer-policy"], "no-referrer")
        self.assertIn("default-src 'none'", page.headers["content-security-policy"])
        paths = re.findall(r'(?:src|href)="([^"]+)"', page.text)
        self.assertEqual(paths, ["/static/icon.svg", "/static/style.css", "/static/invitation.js", "/"])
        for path in paths:
            self.assertEqual((await self.http.get(path)).status_code, 200, path)

    def test_browser_code_keeps_nothing_in_the_browser(self):
        for file in STATIC_DIR.glob("*.js"):
            stored = r"localStorage|sessionStorage|indexedDB|document\.cookie|https?://|console\."
            self.assertNotRegex(file.read_text(encoding="utf-8"), stored, file.name)

    def test_invitation_limits_are_those_of_the_server(self):
        page = (STATIC_DIR / "invitation.html").read_text(encoding="utf-8")
        low, high = passwords.MIN_LENGTH, passwords.MAX_LENGTH
        self.assertIn(f'data-min="{low}" data-max="{high}"', page)
        self.assertIn(f"Use de {low} a {high} caracteres.", page)
        name = FirstAccess.model_json_schema()["properties"]["nome"]
        self.assertIn(f'minlength="{name["minLength"]}" maxlength="{name["maxLength"]}"', page)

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

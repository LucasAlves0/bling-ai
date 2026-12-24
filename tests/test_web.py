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
        own = {"/", "/static/icon.svg", "/static/icons.svg", "/static/brand/icon-192.png", "/static/invitation.js"}
        own |= {f"/static/fonts/dm-sans-{weight}.woff" for weight in (400, 700)}
        own |= {f"/static/{name}.css" for name in ("tokens", "components", "layout")} | {"/static/theme.js"}
        self.assertEqual({path.partition("#")[0] for path in paths}, own)
        for path in own:
            self.assertEqual((await self.http.get(path)).status_code, 200, path)

    async def test_unknown_address_has_a_page_and_the_api_keeps_its_answer(self):
        browser = {"accept": "text/html,application/xhtml+xml,*/*;q=0.8"}
        page = await self.http.get("/nao-existe?dado=particular", headers=browser)
        self.assertEqual((page.status_code, page.headers["cache-control"]), (404, "no-store"))
        self.assertIn("default-src 'none'", page.headers["content-security-policy"])
        self.assertIn("Página não encontrada", page.text)
        self.assertNotIn("particular", page.text)
        for path in re.findall(r'(?:src|href)="([^"]+)"', page.text):
            self.assertEqual((await self.http.get(path)).status_code, 200, path)
        for answer in (
            await self.http.get("/nao-existe"),
            await self.http.post("/nao-existe", headers=browser),
            await self.http.get("/static/nao-existe.js", headers=browser),
        ):
            self.assertEqual((answer.status_code, answer.json()), (404, {"detail": "Not Found"}))

    async def test_fonts_come_from_here_and_carry_their_licence(self):
        page = await self.http.get("/")
        self.assertIn("font-src 'self'", page.headers["content-security-policy"])
        self.assertNotIn("unsafe", page.headers["content-security-policy"])
        font = await self.http.get("/static/fonts/dm-sans-400.woff")
        self.assertEqual((font.status_code, font.headers["content-type"]), (200, "font/woff"))
        self.assertIn("SIL Open Font License", (await self.http.get("/static/fonts/OFL.txt")).text)

    def test_the_visible_name_is_teseu(self):
        for file in STATIC_DIR.glob("*.html"):
            page = file.read_text(encoding="utf-8")
            self.assertRegex(page, r"<title>([^<]+ · )?Teseu</title>", file.name)
            self.assertNotIn("Bling AI", page, file.name)

    def test_browser_code_keeps_nothing_in_the_browser(self):
        for file in STATIC_DIR.glob("*.js"):
            stored = r"localStorage|sessionStorage|indexedDB|document\.cookie|https?://|console\."
            text = file.read_text(encoding="utf-8")
            if file.name == "theme.js":
                # A única exceção: uma de três palavras, em dois nomes. tests/ui/theme.test.mjs confere o que é gravado.
                self.assertEqual(text.count("setItem("), 1)
                self.assertIn('const CHOICES = ["light", "dark", "auto"];', text)
                self.assertIn("setItem(key, valid(value))", text)
                stored = stored.removeprefix("localStorage|")
            if file.name == "ui.js":  # o nome do formato SVG, que nada busca na rede
                text = text.replace('"http://www.w3.org/2000/svg"', "")
            self.assertNotRegex(text, stored, file.name)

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

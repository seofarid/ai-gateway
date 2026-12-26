import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import httpx

APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))


class MockTransport(httpx.AsyncBaseTransport):
    def __init__(self, handler):
        self.handler = handler

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self.handler(request)


class TestAiGateway(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        os.environ["DATA_DIR"] = cls._tmp.name
        os.environ["SESSION_SECRET"] = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
        os.environ["DEFAULT_ADMIN_PASSWORD"] = "TestAdminPass#2026"
        os.environ["BACKEND_URLS"] = "http://mock-node1:11434,http://mock-node2:11434"
        os.environ["ENGINE_MODE"] = "ollama"
        os.environ["COOKIE_SECURE"] = "false"
        os.environ["CUSTOM_DOMAIN_ENABLED"] = "false"

        from fastapi.testclient import TestClient
        import main

        cls.main_mod = main
        cls.TestClient = TestClient

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _login(self, client, password: str = "TestAdminPass#2026"):
        res = client.post("/login", data={"password": password}, follow_redirects=False)
        self.assertEqual(res.status_code, 303, res.text)
        dash = client.get("/dashboard")
        self.assertEqual(dash.status_code, 200)
        marker = 'name="csrf-token" content="'
        idx = dash.text.find(marker)
        self.assertNotEqual(idx, -1)
        start = idx + len(marker)
        end = dash.text.find('"', start)
        return dash.text[start:end]

    def test_01_health_security_and_cors(self):
        with self.TestClient(self.main_mod.app) as client:
            h = client.get("/health")
            self.assertEqual(h.status_code, 200)
            body = h.json()
            self.assertEqual(body["status"], "ok")
            self.assertEqual(h.headers.get("X-Frame-Options"), "DENY")
            self.assertEqual(h.headers.get("X-Content-Type-Options"), "nosniff")
            self.assertIn("default-src 'self'", h.headers.get("Content-Security-Policy", ""))

            opt = client.options("/v1/chat/completions", headers={"Origin": "https://example.org"})
            self.assertEqual(opt.status_code, 204)
            self.assertEqual(opt.headers.get("Access-Control-Allow-Origin"), "*")

            unauth_admin = client.get("/admin/stats")
            self.assertEqual(unauth_admin.status_code, 401)
            self.assertIsNone(unauth_admin.headers.get("Access-Control-Allow-Origin"))

            csrf = self._login(client)
            self.assertTrue(len(csrf) > 10)
            for page_path in ("/dashboard", "/models", "/api-keys", "/logs", "/docs", "/chat", "/settings"):
                pg = client.get(page_path)
                self.assertEqual(pg.status_code, 200, page_path)

    def test_02_custom_domain_default_off_and_ssrf_safe_check(self):
        with self.TestClient(self.main_mod.app) as client:
            csrf = self._login(client)
            res = client.get("/admin/custom-domain")
            self.assertEqual(res.status_code, 200)
            data = res.json()
            self.assertFalse(data["enabled"])
            self.assertEqual(data["mode"], "caddy")

            site_caddy = Path(os.environ["DATA_DIR"]) / "custom_domain" / "site.caddy"
            self.assertFalse(site_caddy.exists())

            bad = client.post(
                "/admin/custom-domain",
                headers={"X-CSRF-Token": csrf},
                json={"enabled": True, "domain": "localhost", "mode": "caddy"},
            )
            self.assertEqual(bad.status_code, 400)

            ok = client.post(
                "/admin/custom-domain",
                headers={"X-CSRF-Token": csrf},
                json={
                    "enabled": True,
                    "domain": "ai.example.org",
                    "mode": "caddy",
                    "email": "admin@example.org",
                    "proxy_trust_mode": "reverse_proxy",
                },
            )
            self.assertEqual(ok.status_code, 200)
            self.assertTrue(ok.json()["enabled"])
            self.assertTrue(site_caddy.exists())
            caddy_txt = site_caddy.read_text(encoding="utf-8")
            self.assertIn("ai.example.org {", caddy_txt)
            self.assertIn("flush_interval -1", caddy_txt)
            self.assertIn("server_name ai.example.org;", ok.json()["nginx_config"])

            with patch("services.custom_domain._resolve_public_ips_sync", return_value=([], ["127.0.0.1"])):
                dns = client.post(
                    "/admin/custom-domain/check",
                    headers={"X-CSRF-Token": csrf},
                    json={"domain": "ai.example.org"},
                )
                self.assertEqual(dns.status_code, 200)
                self.assertFalse(dns.json()["https_ok"])
                self.assertEqual(dns.json()["private_ips"], ["127.0.0.1"])

            off = client.post(
                "/admin/custom-domain",
                headers={"X-CSRF-Token": csrf},
                json={"enabled": False, "domain": "ai.example.org", "mode": "caddy"},
            )
            self.assertEqual(off.status_code, 200)
            self.assertFalse(off.json()["enabled"])
            self.assertFalse(site_caddy.exists())

    def test_03_api_keys_quotas_failover_and_openai_endpoints(self):
        calls = []

        async def mock_handler(request: httpx.Request) -> httpx.Response:
            calls.append(str(request.url))
            url_s = str(request.url)
            if url_s.endswith("/v1/models"):
                return httpx.Response(200, json={"object": "list", "data": [{"id": "gemma4:e2b-it-qat"}, {"id": "qwen3:8b"}]})
            if "mock-node1" in url_s and "/v1/chat/completions" in url_s:
                return httpx.Response(503, json={"error": "Node 1 busy"})
            if "/v1/chat/completions" in url_s:
                payload = json.loads(request.content.decode("utf-8"))
                if payload.get("stream"):
                    sse = (
                        'data: {"choices":[{"delta":{"content":"Hello "}}]}\n\n'
                        'data: {"choices":[{"delta":{"content":"Farid"}}],"usage":{"prompt_tokens":10,"completion_tokens":5}}\n\n'
                        "data: [DONE]\n\n"
                    ).encode("utf-8")
                    return httpx.Response(200, content=sse, headers={"content-type": "text/event-stream"})
                return httpx.Response(
                    200,
                    json={
                        "id": "chatcmpl-1",
                        "choices": [{"message": {"role": "assistant", "content": "OK"}}],
                        "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
                    },
                )
            if "/v1/completions" in url_s:
                return httpx.Response(
                    200,
                    json={"choices": [{"text": "1, 1, 2"}], "usage": {"prompt_tokens": 4, "completion_tokens": 3}},
                )
            if "/v1/embeddings" in url_s:
                return httpx.Response(
                    200,
                    json={"data": [{"embedding": [0.1, 0.2]}], "usage": {"prompt_tokens": 6, "completion_tokens": 0}},
                )
            return httpx.Response(404, json={"detail": "not found"})

        with self.TestClient(self.main_mod.app) as client:
            self.main_mod.app.state.http_client = httpx.AsyncClient(transport=MockTransport(mock_handler))
            csrf = self._login(client)

            no_csrf = client.post("/admin/keys", json={"name": "Bad"})
            self.assertEqual(no_csrf.status_code, 403)

            ck = client.post(
                "/admin/keys",
                headers={"X-CSRF-Token": csrf},
                json={
                    "name": "Test App",
                    "allowed_model": "gemma4:e2b-it-qat",
                    "daily_request_limit": 4,
                    "bypass_global": True,
                },
            )
            self.assertEqual(ck.status_code, 200, ck.text)
            key_id = ck.json()["id"]
            raw_key = ck.json()["api_key"]
            self.assertTrue(raw_key.startswith("farid_"))

            auth_hdr = {"Authorization": f"Bearer {raw_key}"}

            models_res = client.get("/v1/models", headers=auth_hdr)
            self.assertEqual(models_res.status_code, 200)
            self.assertEqual([m["id"] for m in models_res.json()["data"]], ["gemma4:e2b-it-qat"])

            single_m = client.get("/v1/models/gemma4:e2b-it-qat", headers=auth_hdr)
            self.assertEqual(single_m.status_code, 200)

            forbidden = client.post(
                "/v1/chat/completions",
                headers=auth_hdr,
                json={"model": "qwen3:8b", "messages": [{"role": "user", "content": "hi"}]},
            )
            self.assertEqual(forbidden.status_code, 403)

            chat_res = client.post(
                "/v1/chat/completions",
                headers=auth_hdr,
                json={"model": "gemma4:e2b-it-qat", "messages": [{"role": "user", "content": "hi"}]},
            )
            self.assertEqual(chat_res.status_code, 200)
            self.assertEqual(chat_res.json()["choices"][0]["message"]["content"], "OK")

            stream_res = client.post(
                "/v1/chat/completions",
                headers=auth_hdr,
                json={"model": "gemma4:e2b-it-qat", "messages": [{"role": "user", "content": "hi"}], "stream": True},
            )
            self.assertEqual(stream_res.status_code, 200)
            self.assertIn("Farid", stream_res.text)

            comp_res = client.post(
                "/v1/completions",
                headers=auth_hdr,
                json={"model": "gemma4:e2b-it-qat", "prompt": "fib"},
            )
            self.assertEqual(comp_res.status_code, 200)

            emb_res = client.post(
                "/v1/embeddings",
                headers=auth_hdr,
                json={"model": "gemma4:e2b-it-qat", "input": "test"},
            )
            self.assertEqual(emb_res.status_code, 200)

            quota_hit = client.post(
                "/v1/embeddings",
                headers=auth_hdr,
                json={"model": "gemma4:e2b-it-qat", "input": "over quota"},
            )
            self.assertEqual(quota_hit.status_code, 429)

            rot = client.post(f"/admin/keys/{key_id}/rotate", headers={"X-CSRF-Token": csrf})
            self.assertEqual(rot.status_code, 200)
            new_key = rot.json()["api_key"]
            self.assertNotEqual(new_key, raw_key)
            old_try = client.get("/v1/models", headers=auth_hdr)
            self.assertEqual(old_try.status_code, 401)
            new_try = client.get("/v1/models", headers={"Authorization": f"Bearer {new_key}"})
            self.assertEqual(new_try.status_code, 200)
            still_quota = client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {new_key}"},
                json={"model": "gemma4:e2b-it-qat", "messages": [{"role": "user", "content": "hi"}]},
            )
            self.assertEqual(still_quota.status_code, 429)

            logs = client.get("/admin/logs")
            self.assertEqual(logs.status_code, 200)
            self.assertGreaterEqual(logs.json()["total"], 4)

            ip_lock = client.post(
                f"/admin/keys/{key_id}/limits",
                headers={"X-CSRF-Token": csrf},
                json={
                    "allowed_model": "*",
                    "rate_limit_max": 0,
                    "rate_limit_window_sec": 60,
                    "ip_limit_max": 0,
                    "ip_cooldown_sec": 0,
                    "bypass_global": True,
                    "daily_request_limit": 0,
                    "daily_token_limit": 0,
                    "ip_allowlist": "203.0.113.5",
                },
            )
            self.assertEqual(ip_lock.status_code, 200)
            blocked_ip = client.get("/v1/models", headers={"Authorization": f"Bearer {new_key}"})
            self.assertEqual(blocked_ip.status_code, 403)

    def test_04_playground_uploads_edit_regenerate_and_cleanup(self):
        async def mock_chat(request: httpx.Request) -> httpx.Response:
            sse = b'data: {"choices":[{"delta":{"content":"Analyzed successfully."}}]}\n\ndata: [DONE]\n\n'
            return httpx.Response(200, content=sse, headers={"content-type": "text/event-stream"})

        with self.TestClient(self.main_mod.app) as client:
            self.main_mod.app.state.http_client = httpx.AsyncClient(transport=MockTransport(mock_chat))
            csrf = self._login(client)

            bad_png = client.post(
                "/admin/chat",
                headers={"X-CSRF-Token": csrf},
                data={"model": "gemma4:e2b-it-qat", "message": "check"},
                files={"file": ("fake.png", b"NOT_A_PNG", "image/png")},
            )
            self.assertEqual(bad_png.status_code, 400)

            png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
            good_png = client.post(
                "/admin/chat",
                headers={"X-CSRF-Token": csrf},
                data={"model": "gemma4:e2b-it-qat", "message": "describe", "quran_lookup": "false", "web_search": "false"},
                files={"file": ("photo.png", png_bytes, "image/png")},
            )
            self.assertEqual(good_png.status_code, 200)
            conv_id = int(good_png.headers["X-Conversation-Id"])

            docx_buf = io.BytesIO()
            with zipfile.ZipFile(docx_buf, "w") as zf:
                zf.writestr(
                    "word/document.xml",
                    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Hello DOCX</w:t></w:r></w:p></w:body></w:document>',
                )
            docx_res = client.post(
                "/admin/chat",
                headers={"X-CSRF-Token": csrf},
                data={"conversation_id": str(conv_id), "model": "gemma4:e2b-it-qat", "message": "read doc", "quran_lookup": "false", "web_search": "false"},
                files={"file": ("notes.docx", docx_buf.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
            )
            self.assertEqual(docx_res.status_code, 200)

            conv = client.get(f"/admin/conversations/{conv_id}").json()
            self.assertEqual(len(conv["messages"]), 4)
            img_url = conv["messages"][0]["attachment_url"]
            self.assertTrue(img_url.startswith("/admin/uploads/img_"))
            img_fetch = client.get(img_url)
            self.assertEqual(img_fetch.status_code, 200)
            self.assertEqual(img_fetch.content, png_bytes)

            stored_file = Path(os.environ["DATA_DIR"]) / "uploads" / img_url.rsplit("/", 1)[-1]
            self.assertTrue(stored_file.exists())

            first_msg_id = conv["messages"][0]["id"]
            edit_res = client.put(
                f"/admin/conversations/{conv_id}/messages/{first_msg_id}",
                headers={"X-CSRF-Token": csrf},
                json={"content": "Updated prompt"},
            )
            self.assertEqual(edit_res.status_code, 200)

            regen_res = client.post(
                f"/admin/conversations/{conv_id}/regenerate",
                headers={"X-CSRF-Token": csrf},
                data={"model": "gemma4:e2b-it-qat", "quran_lookup": "false", "web_search": "false"},
            )
            self.assertEqual(regen_res.status_code, 200)

            del_res = client.delete(f"/admin/conversations/{conv_id}", headers={"X-CSRF-Token": csrf})
            self.assertEqual(del_res.status_code, 200)
            self.assertFalse(stored_file.exists())

            backup = client.get("/admin/backup/export")
            self.assertEqual(backup.status_code, 200)
            b_json = backup.json()
            self.assertNotIn("password_hash", json.dumps(b_json))
            self.assertNotIn("key_hash", json.dumps(b_json))

    def test_05_session_revocation_and_lockout(self):
        with self.TestClient(self.main_mod.app) as client_a:
            csrf_a = self._login(client_a)
            with self.TestClient(self.main_mod.app) as client_b:
                csrf_b = self._login(client_b)
                rev = client_b.post("/admin/sessions/revoke", headers={"X-CSRF-Token": csrf_b})
                self.assertEqual(rev.status_code, 200)
                csrf_b = rev.json()["csrf_token"]
                self.assertEqual(client_b.get("/admin/stats").status_code, 200)
                self.assertEqual(client_a.get("/admin/stats").status_code, 401)

                pw_res = client_b.post(
                    "/admin/password",
                    headers={"X-CSRF-Token": csrf_b},
                    json={"current_password": "TestAdminPass#2026", "new_password": "NewStrongPass#2026"},
                )
                self.assertEqual(pw_res.status_code, 200)
                self.assertTrue(pw_res.json().get("csrf_token"))
                self.assertEqual(client_b.get("/admin/stats").status_code, 200)

        with self.TestClient(self.main_mod.app) as brute_client:
            for _ in range(5):
                r = brute_client.post("/login", data={"password": "wrongpassword"})
                self.assertEqual(r.status_code, 401)
            locked = brute_client.post("/login", data={"password": "NewStrongPass#2026"})
            self.assertEqual(locked.status_code, 429)


if __name__ == "__main__":
    unittest.main()

import gzip
import io
import socket
import ssl
import subprocess
import unittest
from unittest.mock import MagicMock, call, patch

from infrastructure.site_scraping import _worker, fetch_page
from infrastructure.site_scraping._extract import MAX_TEXT

URL = "https://shop.example/item?sku=2"
IP = "93.184.216.34"


def reply(body=b"hello", extra=b"", mime=b"text/html"):
    return (
        b"HTTP/1.1 200 OK\r\nContent-Type: " + mime + b"\r\n" + extra + b"\r\n" + body
    )


def redirect(target):
    return b"HTTP/1.1 302 Found\r\nLocation: " + target + b"\r\n\r\n"


def addresses(*ips):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in ips]


class FetchTests(unittest.TestCase):
    def setUp(self):
        # Exercise the actual HTTP request/response parser without using a network.
        self.dns = self.enterContext(
            patch("socket.getaddrinfo", return_value=addresses(IP))
        )
        self.socket = self.enterContext(patch("socket.socket"))
        self.raw = self.socket.return_value.__enter__.return_value
        self.raw.getpeername.return_value = (IP, 443)
        self.context = self.enterContext(
            patch("ssl.create_default_context")
        ).return_value
        self.stream = MagicMock()
        self.context.wrap_socket.return_value = self.stream

    def run_page(self, *responses):
        self.stream.makefile.side_effect = [
            io.BytesIO(response) for response in responses
        ]
        return _worker.retrieve(URL)

    def test_pins_address_and_preserves_tls_host_and_path(self):
        result = self.run_page(reply())
        self.assertEqual(result, {"status": "ok", "text": "hello", "url": URL})
        self.dns.assert_called_once_with("shop.example.", 443, type=socket.SOCK_STREAM)
        self.raw.connect.assert_called_once_with((IP, 443))
        self.context.wrap_socket.assert_called_once_with(
            self.raw, server_hostname="shop.example"
        )
        request = self.stream.sendall.call_args.args[0]
        self.assertIn(b"GET /item?sku=2 HTTP/1.1\r\n", request)
        self.assertIn(b"Host: shop.example\r\n", request)
        self.assertNotIn(b"Authorization:", request)

    def test_mixed_dns_and_wrong_connected_peer(self):
        self.dns.return_value = addresses(IP, "192.168.1.1")
        self.assertEqual(self.run_page()["error_code"], "blocked_destination")
        self.raw.connect.assert_not_called()
        self.dns.return_value = addresses(IP)
        self.raw.getpeername.return_value = ("8.8.8.8", 443)
        self.assertEqual(self.run_page()["error_code"], "blocked_destination")
        self.context.wrap_socket.assert_not_called()

    def test_same_host_redirect_is_resolved_and_checked_again(self):
        self.dns.side_effect = [addresses(IP), addresses("127.0.0.1")]
        self.assertEqual(
            self.run_page(redirect(b"/final"))["error_code"], "blocked_destination"
        )
        self.assertEqual(self.raw.connect.call_count, 1)

    def test_successful_redirect_retains_original_url(self):
        result = self.run_page(redirect(b"//cdn.example/info"), reply())
        self.assertEqual(result["url"], URL)
        self.assertEqual(result["text"], "hello")
        self.assertEqual(
            self.dns.call_args_list,
            [
                call("shop.example.", 443, type=socket.SOCK_STREAM),
                call("cdn.example.", 443, type=socket.SOCK_STREAM),
            ],
        )

    def test_redirect_policy(self):
        for target in [
            b"//127.0.0.1/",
            b"http://shop.example",
            b"//user@shop.example",
            b"",
        ]:
            self.assertEqual(
                self.run_page(redirect(target))["error_code"], "invalid_redirect"
            )
        self.assertEqual(
            self.run_page(redirect(URL.encode()))["error_code"], "redirect_loop"
        )
        chain = [redirect(f"/{n}".encode()) for n in range(_worker.MAX_REDIRECTS + 1)]
        self.assertEqual(self.run_page(*chain)["error_code"], "redirect_limit")

    def test_extracts_content_without_running_scripts(self):
        html = """<title>Prices</title><style>body {}</style><meta charset=windows-1251>
        <input hidden><div hidden><div>hidden</div>ignored</div>
        <h1>Plan &amp; price</h1><p>From <b>€10</b> a day</p><script>doSomething()</script>
        <p aria-hidden="true">ignore</p><p style="display: none">ignore</p>"""
        result = self.run_page(
            reply(gzip.compress(html.encode("cp1251")), b"Content-Encoding: gzip\r\n")
        )
        self.assertEqual(result["text"], "Prices\nPlan & price\nFrom €10 a day")

    def test_transfer_limits_and_content_validation(self):
        too_big = b"x" * (_worker.MAX_BYTES + 1)
        cases = [
            (reply(extra=b"Content-Length: 8000000\r\n"), "body_too_large"),
            (reply(too_big), "body_too_large"),
            (
                reply(gzip.compress(too_big), b"Content-Encoding: gzip\r\n"),
                "body_too_large",
            ),
            (reply(extra=b"Content-Length: 100\r\n"), "truncated_body"),
            (reply(extra=b"Content-Encoding: br\r\n"), "unsupported_encoding"),
            (reply(mime=b"image/png"), "unsupported_content"),
            (reply(mime=b"text/html; charset=zlib"), "unsupported_charset"),
            (reply(b"<title>Only</title><script>hidden</script>"), "empty_content"),
            (b"HTTP/1.1 429 Rate Limited\r\n\r\n", "http_429"),
        ]
        for response, code in cases:
            with self.subTest(code=code):
                self.assertEqual(self.run_page(response)["error_code"], code)
        body = b"5\r\nhello\r\n0\r\n\r\n"
        self.assertEqual(
            self.run_page(reply(body, b"Transfer-Encoding: chunked\r\n"))["text"],
            "hello",
        )

    def test_truncation_flag_depends_on_actual_size_not_a_marker_in_page_data(self):
        marker = b"\n[GeoLab: page text truncated]"
        exact = b"a" * (MAX_TEXT - len(marker)) + marker
        full = self.run_page(reply(exact, mime=b"text/plain"))
        self.assertEqual(full, {"status": "ok", "text": exact.decode(), "url": URL})
        clipped = self.run_page(reply(b"a" * (MAX_TEXT + 1), mime=b"text/plain"))
        self.assertEqual(clipped, {**full, "truncated": True})

    def test_tls_and_network_errors_are_redacted(self):
        for error, code in [
            (ssl.SSLError("secret"), "tls_error"),
            (TimeoutError(), "timeout"),
            (socket.gaierror("secret"), "dns_error"),
            (OSError("secret"), "network_error"),
        ]:
            self.raw.connect.side_effect = error
            self.assertEqual(
                self.run_page(),
                {"status": "error", "url": URL, "text": None, "error_code": code},
            )

    @patch("subprocess.run", side_effect=subprocess.TimeoutExpired("worker", 12))
    def test_wall_clock_budget_and_no_inherited_secrets(self, run):
        self.assertEqual(fetch_page("http://localhost")["error_code"], "invalid_url")
        run.assert_not_called()
        self.assertEqual(fetch_page(URL)["error_code"], "timeout")
        self.assertEqual(run.call_args.kwargs["env"], {})
        self.assertEqual(run.call_args.kwargs["timeout"], 12)
        self.assertNotIn(URL, run.call_args.args[0])

    def test_selects_one_internal_link_per_topic_from_visible_html(self):
        html = """
        <a href="https://other.example/price">Prices</a>
        <a href="/logout">Prices</a>
        <a hidden href="/hidden">Preise</a>
        <a href="/price.pdf">Preise</a>
        <a href="/price?buy=yes">Preise</a>
        <a href="details#rates"><b>Preise</b></a>
        <a href="/tarife">Tarife</a>
        <a href="/bedingungen/agb/">Mehr</a>
        <a href="/questions">Частые вопросы</a>
        <a href="/de/faq">FAQ</a>
        """
        result = self.run_page(redirect(b"/de/workshop"), reply(html.encode()))
        self.assertEqual(result["final_url"], "https://shop.example/de/workshop")
        self.assertEqual(
            result["related_urls"],
            [
                "https://shop.example/de/details",
                "https://shop.example/bedingungen/agb/",
                "https://shop.example/questions",
            ],
        )

    def test_external_base_does_not_create_internal_links(self):
        result = self.run_page(
            reply(b'<base href="https://other.example/"><a href="faq">FAQ</a>')
        )
        self.assertNotIn("related_urls", result)

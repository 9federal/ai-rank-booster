import unittest
from unittest.mock import patch

from infrastructure.url_intake import normalize_url


class URLTests(unittest.TestCase):
    def test_pure_idempotent_normalization(self):
        examples = {
            "HTTPS://Kursraum.Example.:443#about": "https://kursraum.example/",
            "https://tést.example/е?q=ö&x=%2F#test": "https://xn--tst-bma.example/%D0%B5?q=%C3%B6&x=%2F",
            "https://[2606:4700:4700:0::1111]:443": "https://[2606:4700:4700::1111]/",
            "https://8.8.8.8": "https://8.8.8.8/",
        }
        with patch("socket.getaddrinfo", side_effect=AssertionError):
            for url, expected in examples.items():
                with self.subTest(url=url):
                    self.assertEqual(normalize_url(url), expected)
                    self.assertEqual(normalize_url(expected), expected)

    def test_ambiguous_authorities_and_nonpublic_addresses(self):
        refused = (
            "",
            "localhost",
            "localhost.",
            "local",
            "app.local",
            "metadata.google.internal",
            "your.home.arpa",
            "a..b",
            "-x.example",
            "a-.example",
            "a.example:80",
            "a.example:",
            "a.example:0443",
            "a.example:8443",
            "@a.example",
            "u:p@a.example",
            "a.example\\@b.example",
            "a.example\n/path",
            "a.example/\r\nHost:b.example",
            "a.example/%0a/../\x00",
            "a.example/%\udfff",
            "a.example/\u200b",
            "%31%32%37.0.0.1",
            "127.0.0.1.",
            "0",
            "127.1",
            "0177.0.0.1",
            "0x7f.0x0.0.0x1",
            "2130706433",
            "10.0.0.1",
            "172.20.1.1",
            "192.168.10.1",
            "169.254.169.254",
            "168.63.129.16",
            "100.64.0.1",
            "224.1.1.1",
            "[::]",
            "[::1]",
            "[fe80::1%25lo]",
            "[fc00::1]",
            "[64:ff9b::a00:1]",
            "[::ffff:127.0.0.1]",
            "[2002:7f00:1::]",
            "[2001:db8::1]",
            "[2606:4700:4700::1111]suffix",
            "[ff02::1]",
        )
        for host in refused:
            with self.subTest(host=host), self.assertRaises(ValueError):
                normalize_url("https://" + host)

    def test_requires_bounded_absolute_https(self):
        for url in (
            None,
            {},
            "",
            "http://example.org",
            "//example.org",
            "file:///etc/hosts",
            "javascript:alert(1)",
            "https://example.org/" + "ё" * 500,
            "x" * 3000,
        ):
            with self.assertRaises(ValueError):
                normalize_url(url)

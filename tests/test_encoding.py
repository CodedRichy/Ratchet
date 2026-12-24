"""Content-Encoding: only ask for what you can undo.

The dangerous direction is advertising an encoding this process cannot decode.
The fetch succeeds, the body is compressed bytes, `classify` sees no readable
text and calls it a rendering failure, and the ladder answers by climbing to a
browser -- an expensive way to be handed the same undecodable bytes. So the
header is derived from the decoders that are actually installed, never assumed.
"""

import gzip
import zlib

import pytest

from ratchet.fetchers import (
    _ACCEPT_ENCODING_STDLIB,
    _base_headers,
    _decompress,
    accept_encoding,
)


# -- the advertised header -------------------------------------------------

def test_only_installed_decoders_are_advertised():
    assert accept_encoding(decoders={"gzip", "deflate"}) == "gzip, deflate"
    assert accept_encoding(decoders={"gzip", "deflate", "br"}) == "gzip, deflate, br"


def test_the_order_is_the_one_a_browser_sends():
    """Chrome sends gzip, deflate, br, zstd. Order is part of the shape."""
    full = accept_encoding(decoders={"zstd", "br", "deflate", "gzip"})
    assert full == "gzip, deflate, br, zstd"


def test_an_unknown_decoder_cannot_get_into_the_header():
    assert "lzma" not in accept_encoding(decoders={"gzip", "lzma"})


def test_gzip_is_always_offered():
    """The stdlib has it, so there is no configuration where we offer nothing."""
    assert "gzip" in accept_encoding(decoders=set())


def test_the_base_headers_carry_it():
    h = _base_headers(None, None)
    assert h["Accept-Encoding"] == accept_encoding()


def test_the_stdlib_fallback_asks_for_less_than_httpx_may():
    """urllib decodes gzip and deflate by hand and nothing else."""
    assert _ACCEPT_ENCODING_STDLIB == "gzip, deflate"
    for enc in ("br", "zstd"):
        assert enc not in _ACCEPT_ENCODING_STDLIB


# -- decoding --------------------------------------------------------------

BODY = b"<html><body>real content</body></html>"


def test_gzip_round_trips():
    assert _decompress(gzip.compress(BODY), "gzip") == BODY


def test_deflate_round_trips_in_both_flavours():
    """Servers disagree about whether deflate means zlib-wrapped or raw."""
    assert _decompress(zlib.compress(BODY), "deflate") == BODY
    raw = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    assert _decompress(raw.compress(BODY) + raw.flush(), "deflate") == BODY


def test_a_missing_or_identity_encoding_is_left_alone():
    assert _decompress(BODY, None) == BODY
    assert _decompress(BODY, "identity") == BODY
    assert _decompress(BODY, "") == BODY


def test_the_header_is_matched_case_insensitively():
    assert _decompress(gzip.compress(BODY), "GZIP") == BODY


def test_a_corrupt_body_comes_back_rather_than_raising():
    """A body we can see is wrong beats an exception that hides it."""
    assert _decompress(b"not actually gzip", "gzip") == b"not actually gzip"


def test_an_encoding_we_do_not_handle_is_passed_through_untouched():
    assert _decompress(BODY, "br") == BODY


# -- the branch that exists for challenge pages ----------------------------

class _FakeHTTPError(Exception):
    def __init__(self, body, encoding):
        self._body = body
        self.headers = {"Content-Encoding": encoding}
        self.status = 403
        self.url = "https://a.example/p"

    def read(self):
        return self._body


def test_a_gzipped_challenge_page_survives_the_error_branch(monkeypatch):
    """An HTTP error is a response, and Cloudflare serves interstitials that
    way. It used to skip decompression, so the vendor markers classify needs
    arrived as binary."""
    import urllib.error
    import urllib.request

    from ratchet.classify import Outcome, classify
    from ratchet.fetchers import PlainFetcher

    challenge = (b"<html><head><title>Just a moment...</title></head>"
                 b"<body>__cf_chl_opt</body></html>")

    class Err(urllib.error.HTTPError):
        def __init__(self):
            super().__init__("https://a.example/p", 403, "Forbidden",
                             {"Content-Encoding": "gzip"}, None)
            self._payload = gzip.compress(challenge)

        def read(self):
            return self._payload

    def boom(*a, **k):
        class Opener:
            def open(self, *a, **k):
                raise Err()
        return Opener()

    monkeypatch.setattr(urllib.request, "build_opener", boom)

    f = PlainFetcher()
    r = f._urllib("https://a.example/p", {}, 30.0, None, 0.0)
    assert "Just a moment" in (r.body or ""), "the challenge arrived as binary"

    v = classify(status=r.status, body=r.body, headers=r.headers,
                 rung="plain", url="https://a.example/p")
    assert v.outcome is Outcome.CHALLENGE
    assert v.vendor == "cloudflare"


def test_the_stdlib_path_never_asks_for_what_it_cannot_decode(monkeypatch):
    """If httpx is missing, the request must downgrade its own header."""
    import builtins

    from ratchet.fetchers import PlainFetcher

    real_import = builtins.__import__

    def no_httpx(name, *a, **k):
        if name == "httpx":
            raise ImportError("no httpx")
        return real_import(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", no_httpx)

    seen = {}
    f = PlainFetcher()
    f._urllib = lambda url, hdrs, timeout, proxy, started: seen.update(hdrs)
    f.fetch("https://a.example/p")
    assert seen["Accept-Encoding"] == _ACCEPT_ENCODING_STDLIB


# -- HTTP dates ------------------------------------------------------------
#
# Lives here rather than in the cache tests because it is the same class of bug
# as the encoding one: a value parsed slightly wrong, no exception, and a
# downstream decision quietly made on it.

def test_a_zoneless_http_date_is_read_as_utc_not_local_time():
    """`-0000` is legal and means "UTC, local zone unknown". Read as local
    time it is wrong by the machine's offset -- 5.5 hours in IST -- and west
    of UTC that makes an Expires look later than the origin meant, which
    serves stale bytes as fresh."""
    from ratchet.cache import _http_date

    gmt = _http_date("Thu, 01 Jan 2026 00:00:00 GMT")
    for equivalent in ("Thu, 01 Jan 2026 00:00:00 -0000",
                       "Thu, 01 Jan 2026 00:00:00 UT",
                       "Thu, 01 Jan 2026 00:00:00"):
        assert _http_date(equivalent) == gmt, equivalent


def test_a_real_offset_is_still_honoured():
    from ratchet.cache import _http_date

    assert (_http_date("Thu, 01 Jan 2026 00:00:00 +0530")
            == _http_date("Wed, 31 Dec 2025 18:30:00 GMT"))


def test_an_unparseable_date_is_none_rather_than_a_guess():
    from ratchet.cache import _http_date

    for junk in ("", "soon", "Thu, 99 Xxx 2026 00:00:00 GMT", "0"):
        assert _http_date(junk) is None

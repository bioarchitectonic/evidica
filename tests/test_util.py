"""parse_year + looks_like_pdf — the two documented v2.0 bug fixes."""
import socket
from evidica.util import parse_year, looks_like_pdf, find_free_port

def test_parse_year_plain():
    assert parse_year("2018") == 2018

def test_parse_year_range():
    assert parse_year("2019-2020") == 2019

def test_parse_year_text_date():
    assert parse_year("Spring 2018") == 2018

def test_parse_year_missing():
    assert parse_year(None) is None
    assert parse_year("") is None
    assert parse_year("no year here") is None

_REAL_PDF = b"%PDF-1.7\n" + b"x" * 3000

def test_looks_like_pdf_accepts_real_pdf():
    assert looks_like_pdf(_REAL_PDF) is True

def test_looks_like_pdf_rejects_html():
    assert looks_like_pdf(b"<!doctype html>" + b"x" * 3000) is False

def test_looks_like_pdf_rejects_captcha():
    assert looks_like_pdf(b"   please solve this CAPTCHA " + b"x" * 3000) is False

def test_looks_like_pdf_rejects_tiny_and_empty():
    assert looks_like_pdf(b"%PDF-1.4 short") is False   # under the size floor
    assert looks_like_pdf(b"") is False

def test_find_free_port_returns_preferred_when_free():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0)); free = s.getsockname()[1]; s.close()
    assert find_free_port(free) == free

def test_find_free_port_skips_busy_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0)); busy = s.getsockname()[1]; s.listen()
    try:
        got = find_free_port(busy)
        assert got != busy and got > busy
    finally:
        s.close()

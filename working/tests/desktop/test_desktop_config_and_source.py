"""Backend-address validation and source-level safety scans for the desktop package (no Qt needed)."""
import re
from pathlib import Path

import pytest

from desktop.config import DEFAULT_BACKEND_URL, BackendUrlError, is_loopback_host, validate_backend_url

ROOT = Path(__file__).resolve().parents[2]


def test_default_is_loopback_8000():
    assert DEFAULT_BACKEND_URL == "http://127.0.0.1:8000" and validate_backend_url(DEFAULT_BACKEND_URL) == DEFAULT_BACKEND_URL


@pytest.mark.parametrize("url,expected", [
    ("http://127.0.0.1:8000", "http://127.0.0.1:8000"), ("http://127.0.0.1:8000/", "http://127.0.0.1:8000"),
    ("http://localhost:9000", "http://localhost:9000"), ("http://LOCALHOST", "http://localhost"),
    ("http://[::1]:8000", "http://[::1]:8000"), ("https://127.0.0.1:8443", "https://127.0.0.1:8443"),
    ("http://127.0.0.2:8000", "http://127.0.0.2:8000")])
def test_loopback_addresses_are_accepted(url, expected):
    assert validate_backend_url(url) == expected


@pytest.mark.parametrize("url", [
    "http://example.com", "http://192.168.1.10:8000", "http://10.0.0.5", "http://0.0.0.0:8000", "http://8.8.8.8",
    "http://127.0.0.1.evil.com", "http://localhost.evil.com", "http://evil.com#@127.0.0.1", "http://127.0.0.1@evil.com",
    "http://user:pw@127.0.0.1:8000", "http://127.0.0.1:8000/api", "http://127.0.0.1:8000/?x=1", "http://127.0.0.1:8000/#frag",
    "ftp://127.0.0.1", "file:///etc/passwd", "127.0.0.1:8000", "//127.0.0.1", "", " http://127.0.0.1", "http://127.0.0.1 ",
    "http://127.0.0.1:0", "http://127.0.0.1:99999", "http://127.0.0.1:abc", "http://[::2]:8000", "http://127.0.0.1;x",
    "http://localhost\n.evil.com", "x" * 500, None, 5, b"http://127.0.0.1"])
def test_everything_else_is_refused_without_echoing_it(url):
    with pytest.raises(BackendUrlError) as e:
        validate_backend_url(url)
    if isinstance(url, str) and len(url) > 3:
        assert url.strip() not in str(e.value)


def test_loopback_host_helper():
    assert is_loopback_host("127.0.0.1") and is_loopback_host("::1") and is_loopback_host("[::1]") and is_loopback_host("LocalHost")
    assert not any(is_loopback_host(h) for h in (None, "", "example.com", "10.0.0.1", "0.0.0.0", "127.0.0.1.evil.com"))


def _code_only(text: str) -> str:
    """Source without comments and docstrings (so prose may mention forbidden words)."""
    import ast
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body \
                and isinstance(node.body[0], ast.Expr) and isinstance(getattr(node.body[0], "value", None), ast.Constant) \
                and isinstance(node.body[0].value.value, str):
            node.body[0].value.value = ""
    return ast.unparse(tree)


def _sources():
    return {p.relative_to(ROOT).as_posix(): p.read_text() for p in (ROOT / "desktop").rglob("*.py")}


def test_desktop_never_persists_secrets_or_reads_configuration():
    banned = [r"\bopen\(", r"write_text|write_bytes", r"QSettings", r"keyring", r"pickle|shelve|marshal", r"sqlite3|psycopg|sqlalchemy",
              r"os\.environ|getenv|dotenv", r"\.env\b", r"pgpass", r"subprocess|os\.system", r"QFile|QSaveFile|QStandardPaths",
              r"\bprint\(.*(token|password)", r"logging|logger", r"verify\s*=\s*False", r"xmlrpc|ServerProxy|odoo_mcp|odoo\.|odoo_"]
    for path, text in _sources().items():
        code = _code_only(text)
        for pattern in banned:
            assert not re.search(pattern, code, re.I), (path, pattern)


def test_desktop_does_not_import_the_backend_package():
    for path, text in _sources().items():
        assert not re.search(r"^\s*(from|import)\s+app(\.|\s|$)", text, re.M), path


def test_desktop_requirements_are_separate_from_the_backend_ones():
    desktop = (ROOT / "requirements-desktop.txt").read_text()
    backend = (ROOT / "requirements.txt").read_text()
    assert "PySide6" in desktop and "pytest-qt" in desktop and "PySide6" not in backend and "pytest-qt" not in backend


def test_the_entry_point_refuses_non_loopback_addresses_before_starting_qt(capsys):
    from desktop import app
    assert app.main(["--backend-url", "http://example.com:8000"]) == 2
    err = capsys.readouterr().err
    assert "Refused" in err and "example.com" not in err
    assert app.parse_args([]).backend_url == DEFAULT_BACKEND_URL

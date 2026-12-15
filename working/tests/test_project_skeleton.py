import re
from pathlib import Path

import pytest

import app.config as cfg
from app.main import app, create_app

ROOT = Path(__file__).resolve().parents[1]


def test_expected_structure_exists():
    for p in ("app/main.py", "app/config.py", "app/api", "app/services", "app/odoo", "app/models",
              "app/cache", "tests", "scripts", "requirements.txt", ".env.example", ".gitignore", "README.md"):
        assert (ROOT / p).exists(), p


def test_no_real_env_file_is_created(tmp_path, monkeypatch):
    """Application code must never create a .env file.

    Checked in an isolated, empty directory. This test does not look at, read or require anything in the
    project folder itself, because a developer may keep a private .env there; that file is theirs and is
    never touched by the code or the tests.
    """
    monkeypatch.chdir(tmp_path)
    cfg.load_settings({})
    assert create_app() is not app
    assert list(tmp_path.iterdir()) == [], "loading settings or building the app created a file"
    writes_to_dotenv = re.compile(r"(open|write_text|write_bytes|touch|copyfile|copy|rename|replace)\([^)]*\.env\b")
    for f in list((ROOT / "app").rglob("*.py")) + list((ROOT / "scripts").glob("*.py")):
        assert not writes_to_dotenv.search(f.read_text()), f


def test_gitignore_protects_secrets_and_environment():
    lines = (ROOT / ".gitignore").read_text().split()
    assert ".env" in lines and ".venv/" in lines


def test_env_example_has_no_secret_values():
    values = {}
    for line in (ROOT / ".env.example").read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            k, _, v = line.partition("=")
            values[k] = v
    for secret in ("ODOO_ENV", "ODOO_TEST_DB", "ODOO_TEST_USERNAME", "ODOO_TEST_PASSWORD", "ODOO_PROD_URL",
                   "ODOO_PROD_DB", "ODOO_PROD_USERNAME", "ODOO_PROD_PASSWORD"):
        assert values[secret] == "", secret


def test_bind_host_is_loopback_only():
    assert cfg.BIND_HOST == "127.0.0.1"
    assert cfg.assert_loopback("127.0.0.1") == "127.0.0.1"
    for bad in ("0.0.0.0", "192.168.1.5", "localhost", "::", ""):
        with pytest.raises(cfg.ConfigError):
            cfg.assert_loopback(bad)


def test_settings_default_to_not_configured():
    s = cfg.load_settings({})
    assert s.is_configured is False and s.odoo_url is None


def test_settings_never_reveal_the_password():
    s = cfg.load_settings({"ODOO_ENV": "test", "ODOO_TEST_DB": "d", "ODOO_TEST_USERNAME": "u",
                           "ODOO_TEST_PASSWORD": "S3cretValue"})
    assert s.is_configured
    assert "S3cretValue" not in repr(s) and "S3cretValue" not in str(s)


@pytest.mark.parametrize("env", [{"ODOO_ENV": "production", "ODOO_PROD_URL": "ftp://x"},
                                 {"ODOO_ENV": "production", "ODOO_PROD_URL": "not a url"}, {"ODOO_TIMEOUT": "abc"},
                                 {"ODOO_TIMEOUT": "0"}, {"ODOO_TIMEOUT": "999"}])
def test_invalid_configuration_is_rejected(env):
    with pytest.raises(cfg.ConfigError):
        cfg.load_settings(env)


def test_invalid_configuration_message_has_no_secret():
    with pytest.raises(cfg.ConfigError) as e:
        cfg.load_settings({"ODOO_ENV": "production", "ODOO_PROD_URL": "ftp://x", "ODOO_PROD_PASSWORD": "S3cretValue"})
    assert "S3cretValue" not in str(e.value)


def test_app_imports_and_has_no_endpoints_yet():
    assert create_app() is not app
    paths = {r.path for r in app.routes}
    assert paths <= {"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}


def test_source_has_no_odoo_write_calls_and_no_link_to_the_mcp_project():
    forbidden = re.compile(r"\.create\(|\.write\(|\.unlink\(|message_post|execute_kw|odoo_mcp_server")
    # Phase 2B: execute_kw is permitted in exactly one file, the allowlisted connector. Everything
    # else in this scan is unchanged, and the connector is still scanned for the other patterns.
    connector = ROOT / "app" / "odoo" / "xmlrpc_connector.py"
    # Dashboard sync: execute_kw is likewise permitted in exactly one more file, the dedicated read-only
    # transport (approved by the owner). It is still scanned for every other pattern.
    sync_transport = ROOT / "app" / "sync" / "rpc_transport.py"
    forbidden_connector = re.compile(r"\.create\(|\.write\(|\.unlink\(|message_post|odoo_mcp_server")
    for f in (ROOT / "app").rglob("*.py"):
        pattern = forbidden_connector if f in (connector, sync_transport) else forbidden
        assert not pattern.search(f.read_text()), f

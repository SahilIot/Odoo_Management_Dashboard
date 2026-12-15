"""Test/production environment rules. Everything here is mocked: no network, no Odoo."""
import ssl
import xmlrpc.client
from pathlib import Path

import pytest

import app.config as cfg
from app.odoo import xmlrpc_connector as xc
from app.odoo.xmlrpc_connector import OdooConfigurationError, XmlRpcConnector
from tests.test_verify_script import Session
from tests.test_xmlrpc_connector import SECRET, Fakes

ROOT = Path(__file__).resolve().parents[1]
TEST_URL = "http://192.168.1.4:8080"
PROD_URL = "https://odoo.example.com"
PROD_ENV = {"ODOO_ENV": "production", "ODOO_PROD_URL": PROD_URL}


# ---- configuration: test environment ---------------------------------------------------------------
def test_test_environment_accepts_the_specified_http_url_by_default():
    s = cfg.load_settings({"ODOO_ENV": "test"})
    assert s.odoo_env == "test" and s.odoo_url == TEST_URL


def test_test_environment_accepts_the_url_when_given_explicitly_with_a_trailing_slash():
    s = cfg.load_settings({"ODOO_ENV": "test", "ODOO_TEST_URL": TEST_URL + "/"})
    assert s.odoo_url == TEST_URL


@pytest.mark.parametrize("url", ["http://192.168.1.5:8080", "http://192.168.1.4:9999", "https://192.168.1.4:8080",
                                 "https://odoo.example.com", "http://odoo.example.com"])
def test_test_environment_refuses_any_other_address(url):
    with pytest.raises(cfg.ConfigError):
        cfg.load_settings({"ODOO_ENV": "test", "ODOO_TEST_URL": url})


# ---- configuration: production environment ---------------------------------------------------------
def test_production_accepts_https():
    s = cfg.load_settings(PROD_ENV)
    assert s.odoo_env == "production" and s.odoo_url == PROD_URL


def test_production_accepts_https_with_port_and_trailing_slash():
    s = cfg.load_settings({"ODOO_ENV": "production", "ODOO_PROD_URL": "https://odoo.example.com:8443/"})
    assert s.odoo_url == "https://odoo.example.com:8443"


@pytest.mark.parametrize("url", ["http://odoo.example.com", "HTTP://odoo.example.com", "http://odoo.example.com:443"])
def test_production_rejects_http(url):
    with pytest.raises(cfg.ConfigError) as e:
        cfg.load_settings({"ODOO_ENV": "production", "ODOO_PROD_URL": url})
    assert "https" in str(e.value).lower()


@pytest.mark.parametrize("env", [
    {"ODOO_ENV": "production"},
    {"ODOO_ENV": "production", "ODOO_PROD_URL": ""},
    {"ODOO_ENV": "production", "ODOO_PROD_URL": "   "},
])
def test_production_rejects_a_missing_url(env):
    with pytest.raises(cfg.ConfigError) as e:
        cfg.load_settings(env)
    assert "missing" in str(e.value)


@pytest.mark.parametrize("url", ["https://", "not a url", "ftp://odoo.example.com", "https://user:pw@odoo.example.com",
                                 "https://odoo.example.com/odoo", "https://odoo.example.com/?a=1",
                                 "https://odoo.example.com:notaport", "odoo.example.com"])
def test_production_rejects_invalid_urls_without_echoing_them(url):
    with pytest.raises(cfg.ConfigError) as e:
        cfg.load_settings({"ODOO_ENV": "production", "ODOO_PROD_URL": url})
    msg = str(e.value)
    assert "pw@" not in msg and "odoo.example.com" not in msg and "notaport" not in msg


@pytest.mark.parametrize("url", ["https://192.168.1.4:8080", "https://192.168.1.4", "https://192.168.1.4:8443"])
def test_production_cannot_point_at_the_test_server(url):
    with pytest.raises(cfg.ConfigError) as e:
        cfg.load_settings({"ODOO_ENV": "production", "ODOO_PROD_URL": url})
    assert "test server" in str(e.value)


# ---- configuration: the environment value itself ---------------------------------------------------
@pytest.mark.parametrize("value", ["prod", "Production", "TEST", "dev", "staging", "live", "test ; production", "1"])
def test_invalid_environment_values_are_rejected(value):
    with pytest.raises(cfg.ConfigError):
        cfg.load_settings({"ODOO_ENV": value})


def test_environment_is_never_guessed_when_odoo_variables_exist_without_it():
    with pytest.raises(cfg.ConfigError):
        cfg.load_settings({"ODOO_TEST_DB": "d"})
    with pytest.raises(cfg.ConfigError):
        cfg.load_settings({"ODOO_PROD_URL": PROD_URL})
    with pytest.raises(cfg.ConfigError):
        cfg.load_settings({"ODOO_ENV": "  ", "ODOO_TEST_DB": "d"})


def test_nothing_set_means_not_configured_and_never_connects():
    s = cfg.load_settings({})
    assert s.odoo_env is None and s.odoo_url is None and not s.is_configured


def test_legacy_generic_variables_are_refused_as_ambiguous():
    for var in ("ODOO_URL", "ODOO_DB", "ODOO_USERNAME", "ODOO_PASSWORD"):
        with pytest.raises(cfg.ConfigError):
            cfg.load_settings({"ODOO_ENV": "test", var: "x"})


# ---- configuration: credentials cannot cross environments -------------------------------------------
@pytest.mark.parametrize("suffix", ["DB", "USERNAME", "PASSWORD"])
def test_test_environment_refuses_production_credentials_in_the_environment(suffix):
    with pytest.raises(cfg.ConfigError) as e:
        cfg.load_settings({"ODOO_ENV": "test", f"ODOO_PROD_{suffix}": "ProdValue9"})
    assert "ProdValue9" not in str(e.value)


@pytest.mark.parametrize("suffix", ["DB", "USERNAME", "PASSWORD"])
def test_production_refuses_test_credentials_in_the_environment(suffix):
    with pytest.raises(cfg.ConfigError) as e:
        cfg.load_settings({**PROD_ENV, f"ODOO_TEST_{suffix}": "TestValue9"})
    assert "TestValue9" not in str(e.value)


def test_each_environment_reads_only_its_own_credentials():
    t = cfg.load_settings({"ODOO_ENV": "test", "ODOO_TEST_DB": "tdb", "ODOO_TEST_USERNAME": "tu",
                           "ODOO_TEST_PASSWORD": "tk"})
    assert (t.odoo_db, t.odoo_username, t.odoo_password) == ("tdb", "tu", "tk") and t.is_configured
    p = cfg.load_settings({**PROD_ENV, "ODOO_PROD_DB": "pdb", "ODOO_PROD_USERNAME": "pu", "ODOO_PROD_PASSWORD": "pk"})
    assert (p.odoo_db, p.odoo_username, p.odoo_password) == ("pdb", "pu", "pk") and p.is_configured


def test_the_other_environments_url_alone_is_ignored_not_used():
    s = cfg.load_settings({"ODOO_ENV": "test", "ODOO_PROD_URL": PROD_URL})
    assert s.odoo_url == TEST_URL


def test_settings_never_show_the_secret():
    s = cfg.load_settings({**PROD_ENV, "ODOO_PROD_DB": "d", "ODOO_PROD_USERNAME": "u", "ODOO_PROD_PASSWORD": "S3cretValue"})
    assert "S3cretValue" not in repr(s) and "S3cretValue" not in str(s)
    assert "production" in repr(s)


# ---- connector: environment rules --------------------------------------------------------------------
def build(url, environment=None, **kw):
    args = dict(proxy_factory=Fakes().factory, **kw)
    if environment is not None:
        args["environment"] = environment
    return XmlRpcConnector(url, "d", "l", SECRET, **args)


def test_connector_test_environment_accepts_the_http_test_url():
    c = build(TEST_URL, "test")
    assert c.environment == "test" and c.is_encrypted is False and "NOT encrypted" in c.transport_warning


def test_connector_production_accepts_https_and_has_no_warning():
    c = build(PROD_URL, "production")
    assert c.environment == "production" and c.is_encrypted and c.transport_warning is None
    assert c.endpoints == (PROD_URL + "/xmlrpc/2/common", PROD_URL + "/xmlrpc/2/object")


@pytest.mark.parametrize("url", [TEST_URL, "http://odoo.example.com", "http://odoo.example.com:443"])
def test_connector_production_rejects_http(url):
    with pytest.raises(OdooConfigurationError):
        build(url, "production")


def test_connector_defaults_to_production_rules_so_http_is_never_implicit():
    with pytest.raises(OdooConfigurationError):
        build(TEST_URL)          # no environment given: strict (production) rules apply
    assert build(PROD_URL).environment == "production"


@pytest.mark.parametrize("env", ["prod", "Test", "", None, "staging", 1])
def test_connector_rejects_invalid_environment_values(env):
    with pytest.raises(OdooConfigurationError):
        XmlRpcConnector(PROD_URL, "d", "l", SECRET, environment=env)


@pytest.mark.parametrize("url", ["https://192.168.1.4:8080", "https://192.168.1.4"])
def test_production_connector_cannot_be_pointed_at_the_test_server_even_over_https(url):
    with pytest.raises(OdooConfigurationError):
        build(url, "production")


@pytest.mark.parametrize("url", [PROD_URL, "https://192.168.1.4:8080", "http://odoo.example.com", "http://192.168.1.5:8080"])
def test_test_connector_cannot_be_pointed_at_a_production_style_or_other_address(url):
    with pytest.raises(OdooConfigurationError):
        build(url, "test")


def test_rejected_configuration_sends_nothing_and_never_leaks_the_secret():
    fakes = Fakes()
    with pytest.raises(OdooConfigurationError) as e:
        XmlRpcConnector("http://odoo.example.com", "d", "l", SECRET, proxy_factory=fakes.factory,
                        environment="production")
    assert fakes.urls == [] and SECRET not in str(e.value)


def test_connector_repr_names_the_environment_and_hides_the_secret():
    c = build(PROD_URL, "production")
    assert "production" in repr(c) and SECRET not in repr(c) and SECRET not in str(c)


def test_approved_models_and_scope_are_unchanged():
    assert xc.APPROVED_MODELS == ("purchase.order", "project.task", "maintenance.request", "quality.alert",
                                  "helpdesk.ticket")
    assert xc.ALLOWED_METHODS == frozenset({"check_access_rights", "fields_get"})
    assert xc.ACCESS_OPERATIONS == ("read", "create", "write", "unlink")


# ---- TLS verification stays on ------------------------------------------------------------------------
def test_tls_context_verifies_certificate_and_hostname():
    ctx = xc.build_tls_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True
    assert ctx.minimum_version >= ssl.TLSVersion.TLSv1_2


def test_https_transport_uses_the_verifying_context():
    t = xc._SafeTransport(5.0)
    assert t.context.verify_mode == ssl.CERT_REQUIRED and t.context.check_hostname is True


def test_default_factory_builds_a_verifying_https_proxy_without_any_network():
    c = XmlRpcConnector(PROD_URL, "d", "l", SECRET, environment="production")
    proxy = c._default_factory(PROD_URL + "/xmlrpc/2/common")      # constructing a proxy sends nothing
    transport = proxy._ServerProxy__transport
    assert isinstance(transport, xc._SafeTransport)
    assert transport.context.verify_mode == ssl.CERT_REQUIRED and transport.context.check_hostname is True


def test_production_can_never_build_a_plain_http_transport():
    c = XmlRpcConnector(PROD_URL, "d", "l", SECRET, environment="production")
    with pytest.raises(OdooConfigurationError):
        c._default_factory("http://odoo.example.com/xmlrpc/2/common")


def test_test_environment_uses_plain_transport_only_for_the_test_address():
    c = XmlRpcConnector(TEST_URL, "d", "l", SECRET, environment="test")
    proxy = c._default_factory(TEST_URL + "/xmlrpc/2/common")
    assert type(proxy._ServerProxy__transport) is xc._Transport


def test_certificate_failure_is_reported_with_a_fixed_message():
    f = Fakes()
    c = XmlRpcConnector(PROD_URL, "d", "l", SECRET, proxy_factory=f.factory, environment="production")
    f.common.raise_exc = ssl.SSLCertVerificationError("certificate verify failed: self-signed")
    with pytest.raises(xc.OdooConnectionError) as e:
        c.server_version()
    assert "certificate" in str(e.value) and "self-signed" not in str(e.value)


def test_source_never_disables_tls_verification():
    banned = ("CERT_NONE", "_create_unverified_context", "_create_default_https_context", "check_hostname = False",
              "check_hostname=False", "verify_mode =", "verify_mode=", "verify=False", "PROTOCOL_SSLv", "ssl._")
    for f in list((ROOT / "app").rglob("*.py")) + list((ROOT / "scripts").glob("*.py")):
        text = f.read_text()
        for item in banned:
            assert item not in text, (f.name, item)


# ---- verification script: environment handling -------------------------------------------------------
def test_script_refuses_to_run_without_an_explicit_environment():
    s = Session(answers=[])
    assert s.run(environ={}) == 1 and s.prompts == [] and s.fakes.urls == []
    assert "ODOO_ENV" in s.err.getvalue()


def test_script_refuses_an_invalid_environment_before_any_prompt():
    s = Session(answers=[])
    assert s.run(environ={"ODOO_ENV": "prod"}) == 1 and s.prompts == [] and s.fakes.urls == []


def test_script_refuses_when_the_other_environments_credentials_are_present():
    s = Session(answers=[])
    secret = "ProdKey123"
    assert s.run(environ={"ODOO_ENV": "test", "ODOO_PROD_PASSWORD": secret}) == 1
    assert s.prompts == [] and s.fakes.urls == [] and secret not in s.everything


def test_script_production_without_url_stops_before_any_prompt():
    s = Session(answers=[])
    assert s.run(environ={"ODOO_ENV": "production"}) == 1 and s.prompts == [] and s.fakes.urls == []


def test_script_production_with_http_url_stops_before_any_prompt():
    s = Session(answers=[])
    assert s.run(environ={"ODOO_ENV": "production", "ODOO_PROD_URL": "http://odoo.example.com"}) == 1
    assert s.prompts == [] and s.fakes.urls == [] and s.secret_prompts == []


def test_script_test_environment_shows_http_warning_and_uses_the_test_url():
    s = Session()
    assert s.run() == 0
    assert s.environment == "test" and s.connector_args[0] == TEST_URL
    plan = s.out_when_key_requested
    assert "TEST" in plan and "dedicated TEST credentials" in plan and "WARNING: plain HTTP" in plan


def test_script_production_uses_https_url_and_shows_no_http_warning():
    s = Session()
    assert s.run(environ=PROD_ENV) == 0
    assert s.environment == "production" and s.connector_args[0] == PROD_URL
    plan = s.out_when_key_requested
    assert "PRODUCTION" in plan and "never a test key" in plan and "plain HTTP" not in plan
    assert s.urls_when_key_requested == []              # nothing sent before the key was requested
    assert all(u.startswith(PROD_URL) for u in s.fakes.urls)


def test_script_dry_run_names_the_environment_and_sends_nothing():
    s = Session(answers=[])
    assert s.run(["--dry-run"], environ=PROD_ENV) == 0
    text = s.out.getvalue()
    assert "PRODUCTION" in text and PROD_URL in text and "plain HTTP" not in text
    assert s.fakes.urls == [] and s.prompts == [] and s.secret_prompts == []


def test_script_output_never_contains_the_key():
    s = Session()
    assert s.run(environ=PROD_ENV) == 0
    assert SECRET not in s.everything

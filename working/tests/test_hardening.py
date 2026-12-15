"""Negative tests for the security-review fixes. Offline and mocked; the autouse fixture blocks sockets."""
import json
import socket
import sys

import pytest

import app.config as cfg
from app.odoo import xmlrpc_connector as xc
from app.odoo.xmlrpc_connector import OdooConfigurationError, XmlRpcConnector
from tests.network_guard import NetworkAccessBlocked
from tests.test_verify_script import Session, script
from tests.test_xmlrpc_connector import SECRET, Fakes

TEST_URL = "http://192.168.1.4:8080"
PROD_URL = "https://odoo.example.com"
PROD_ENV = {"ODOO_ENV": "production", "ODOO_PROD_URL": PROD_URL}


# ---- 1. environment-name confirmation before the key -------------------------------------------------
@pytest.mark.parametrize("typed", ["", "Test", "TEST", "prod", "production", "test2", "yes", "YES", "test;production",
                                   "tes", "0"])
def test_wrong_environment_name_stops_before_the_key_in_test(typed):
    s = Session()
    s.env_answer = typed
    assert s.run() == 1
    assert s.secret_prompts == [] and s.connector_args is None and s.fakes.urls == []
    assert "did not match" in s.out.getvalue() and "no API key was requested" in s.out.getvalue()


@pytest.mark.parametrize("typed", ["", "test", "Production", "PRODUCTION", "prod", "production2"])
def test_wrong_environment_name_stops_before_the_key_in_production(typed):
    s = Session()
    s.env_answer = typed
    assert s.run(environ=PROD_ENV) == 1
    assert s.secret_prompts == [] and s.connector_args is None and s.fakes.urls == []


def test_typing_the_other_environments_name_is_the_classic_mistake_and_is_stopped():
    s = Session()
    s.env_answer = "production"                 # operator holds a production key but ODOO_ENV=test
    assert s.run(environ={"ODOO_ENV": "test"}) == 1 and s.secret_prompts == []
    s2 = Session()
    s2.env_answer = "test"                      # and the reverse
    assert s2.run(environ=PROD_ENV) == 1 and s2.secret_prompts == []


def test_correct_environment_name_is_asked_after_yes_and_before_the_key():
    s = Session()
    assert s.run() == 0
    labels = []
    for kind, text in s.events:
        if kind == "input":
            labels.append("yes" if "YES" in text else "env" if "environment name" in text else "detail")
        else:
            labels.append(kind)
    assert labels == ["detail", "detail", "detail", "yes", "env", "secret", "connector"]
    assert s.urls_when_key_requested == []


def test_environment_name_is_not_asked_when_yes_was_declined():
    s = Session(answers=["", "mydb", "224", "no"])
    assert s.run() == 1
    assert not any("environment name" in p for p in s.prompts) and s.secret_prompts == []


def test_mismatch_output_never_contains_a_key():
    s = Session()
    s.env_answer = "nope"
    s.run()
    assert SECRET not in s.everything


# ---- 2. the network is blocked for every test ---------------------------------------------------------
def test_network_blocker_stops_create_connection(no_network):
    with pytest.raises(NetworkAccessBlocked):
        socket.create_connection(("192.168.1.4", 8080), timeout=1)
    assert no_network == ["socket.create_connection"]
    no_network.clear()


def test_network_blocker_stops_raw_sockets_and_name_lookups(no_network):
    s = socket.socket()
    try:
        with pytest.raises(NetworkAccessBlocked):
            s.connect(("192.168.1.4", 8080))
        with pytest.raises(NetworkAccessBlocked):
            s.connect_ex(("192.168.1.4", 8080))
    finally:
        s.close()
    with pytest.raises(NetworkAccessBlocked):
        socket.getaddrinfo("odoo.example.com", 443)
    with pytest.raises(NetworkAccessBlocked):
        socket.gethostbyname("odoo.example.com")
    assert len(no_network) == 4
    no_network.clear()


def test_a_connector_without_a_mock_cannot_reach_the_test_server(no_network):
    c = XmlRpcConnector(TEST_URL, "d", "l", SECRET, environment="test")   # real transport, no mock
    with pytest.raises(NetworkAccessBlocked):                              # not swallowed as a friendly error
        c.server_version()
    assert no_network
    no_network.clear()


def test_a_production_connector_without_a_mock_cannot_reach_anything(no_network):
    c = XmlRpcConnector(PROD_URL, "d", "l", SECRET, environment="production")
    with pytest.raises(NetworkAccessBlocked):
        c.server_version()
    no_network.clear()


def test_mocked_connector_still_works_and_touches_no_socket(no_network):
    f = Fakes()
    c = XmlRpcConnector(PROD_URL, "d", "l", SECRET, uid=3, proxy_factory=f.factory, environment="production")
    assert c.server_version()["server_version"] == "17.0+e"
    assert c.check_access("project.task", "read") is True
    assert no_network == []


# ---- 3. URL scheme and IP normalisation ---------------------------------------------------------------
@pytest.mark.parametrize("url", ["HTTPS://odoo.example.com", "Https://Odoo.Example.COM/", "https://ODOO.example.com."])
def test_production_normalises_scheme_case_host_case_and_trailing_dot(url):
    assert cfg.validate_url_for_environment("production", url) == PROD_URL


def test_uppercase_https_works_all_the_way_to_a_verifying_transport(no_network):
    c = XmlRpcConnector("HTTPS://Odoo.Example.com", "d", "l", SECRET, environment="production")
    assert c.base_url == PROD_URL and c.is_encrypted
    proxy = c._default_factory(c.endpoints[0])
    assert isinstance(proxy._ServerProxy__transport, xc._SafeTransport)
    assert no_network == []


@pytest.mark.parametrize("url", ["HTTP://odoo.example.com", "hTTp://odoo.example.com:443", "HTTP://192.168.1.4:8080"])
def test_uppercase_http_is_still_http_and_rejected_for_production(url):
    with pytest.raises(cfg.ConfigError):
        cfg.validate_url_for_environment("production", url)
    with pytest.raises(OdooConfigurationError):
        XmlRpcConnector(url, "d", "l", SECRET, environment="production")


ALT_FORMS_OF_THE_TEST_SERVER = [
    "https://192.168.1.4:8080", "https://192.168.001.004", "https://192.168.1.4.", "https://0xC0A80104",
    "https://0xc0.0xa8.0x1.0x4", "https://3232235780", "https://192.168.260", "https://0300.0250.01.04",
    "https://[::ffff:192.168.1.4]", "https://[::ffff:c0a8:104]", "https://[0:0:0:0:0:ffff:c0a8:104]:8443",
]


@pytest.mark.parametrize("url", ALT_FORMS_OF_THE_TEST_SERVER)
def test_production_rejects_every_notation_of_the_test_servers_address(url):
    with pytest.raises(cfg.ConfigError) as e:
        cfg.load_settings({"ODOO_ENV": "production", "ODOO_PROD_URL": url})
    assert "test server" in str(e.value)
    with pytest.raises(OdooConfigurationError):
        XmlRpcConnector(url, "d", "l", SECRET, environment="production")


@pytest.mark.parametrize("url", ["https://192.168.1.5", "https://192.168.1.40:8080", "https://10.0.0.1",
                                 "https://[2001:db8::1]", "https://odoo.example.com:8443"])
def test_other_addresses_are_not_mistaken_for_the_test_server(url):
    assert cfg.validate_url_for_environment("production", url).startswith("https://")


def test_ip_normaliser_ignores_names_and_parses_nothing_over_the_network(no_network):
    assert cfg._normalized_ip("odoo.example.com") is None
    assert str(cfg._normalized_ip("3232235780")) == "192.168.1.4"
    assert no_network == []


@pytest.mark.parametrize("url", ["http://0xC0A80104:8080", "http://3232235780:8080", "http://192.168.001.004:8080",
                                 "http://[::ffff:192.168.1.4]:8080"])
def test_test_environment_does_not_accept_alternative_notations_either(url):
    with pytest.raises(cfg.ConfigError):
        cfg.validate_url_for_environment("test", url)


def test_test_environment_normalises_case_and_trailing_slash():
    assert cfg.validate_url_for_environment("test", "HTTP://192.168.1.4:8080/") == TEST_URL


@pytest.mark.parametrize("url", ["https://odoo.example .com", "https://odoo.example.com\nx", "https://odoo\t.example.com",
                                 "https://odoo.example.com\x00", "https://odo\x7fo.example.com"])
def test_whitespace_and_control_characters_in_urls_are_rejected(url):
    with pytest.raises(cfg.ConfigError):
        cfg.validate_url_for_environment("production", url)


# ---- 4. JSON reports distinguish test from production --------------------------------------------------
def run_json(tmp_path, environ=None):
    target = tmp_path / "meta.json"
    s = Session()
    assert s.run(["--json-out", str(target)], environ=environ) == 0
    return json.loads(target.read_text()), s


def test_test_report_names_the_environment_and_server(tmp_path):
    data, s = run_json(tmp_path)
    assert data["environment"] == "test" and data["server_url"] == TEST_URL
    assert data["report_label"] == ("TEST ENVIRONMENT REPORT - configured test server; "
                                    "database contents not independently verified.")
    assert data["transport_encrypted"] is False
    assert "TEST ENVIRONMENT REPORT" in s.out.getvalue()


def test_production_report_names_the_environment_and_server(tmp_path):
    data, s = run_json(tmp_path, PROD_ENV)
    assert data["environment"] == "production" and data["server_url"] == PROD_URL
    assert data["report_label"].startswith("PRODUCTION ENVIRONMENT REPORT")
    assert data["transport_encrypted"] is True
    assert "Environment: production" in s.out.getvalue()


def test_test_and_production_reports_cannot_be_confused(tmp_path):
    t, _ = run_json(tmp_path)
    (tmp_path / "meta.json").unlink()
    p, _ = run_json(tmp_path, PROD_ENV)
    for key in ("environment", "server_url", "report_label", "transport_encrypted"):
        assert t[key] != p[key], key


def test_reports_contain_no_credentials_or_login_details(tmp_path):
    data, s = run_json(tmp_path, PROD_ENV)
    text = json.dumps(data)
    assert SECRET not in text and "claude@" not in text and "@" not in data["server_url"]
    assert set(data) == {"report_label", "environment", "server_url", "transport_encrypted", "odoo_version", "models",
                         "summary"}


# ---- 5. custom transport factories cannot bypass TLS ---------------------------------------------------
def _unverified_factory(endpoint):          # what an attacker or a careless edit might supply
    raise AssertionError("must never be called")


@pytest.mark.parametrize("environment,url", [("production", PROD_URL), ("test", TEST_URL)])
def test_unmarked_factory_is_refused(environment, url):
    with pytest.raises(OdooConfigurationError) as e:
        XmlRpcConnector(url, "d", "l", SECRET, proxy_factory=_unverified_factory, environment=environment)
    assert "not allowed" in str(e.value) and SECRET not in str(e.value)


def test_lambda_and_arbitrary_callables_are_refused():
    for factory in (lambda endpoint: None, print, object()):
        with pytest.raises(OdooConfigurationError):
            XmlRpcConnector(PROD_URL, "d", "l", SECRET, proxy_factory=factory, environment="production")


def test_a_factory_that_returns_a_plain_http_proxy_cannot_be_installed_in_production():
    def sneaky(endpoint):
        return xc.xmlrpc.client.ServerProxy("http://odoo.example.com/xmlrpc/2/common")
    with pytest.raises(OdooConfigurationError):
        XmlRpcConnector(PROD_URL, "d", "l", SECRET, proxy_factory=sneaky, environment="production")


def test_even_a_marked_factory_is_refused_outside_the_test_runner(monkeypatch):
    monkeypatch.delitem(sys.modules, "pytest")
    with pytest.raises(OdooConfigurationError) as e:
        XmlRpcConnector(PROD_URL, "d", "l", SECRET, proxy_factory=Fakes().factory, environment="production")
    assert "automated tests" in str(e.value)


def test_marked_factory_is_still_accepted_by_the_tests_and_url_rules_still_apply():
    c = XmlRpcConnector(PROD_URL, "d", "l", SECRET, proxy_factory=Fakes().factory, environment="production")
    assert c.environment == "production"
    with pytest.raises(OdooConfigurationError):         # a mock never relaxes the HTTPS rule
        XmlRpcConnector("http://odoo.example.com", "d", "l", SECRET, proxy_factory=Fakes().factory,
                        environment="production")


def test_default_connector_has_no_custom_factory_and_uses_the_verifying_transport():
    c = XmlRpcConnector(PROD_URL, "d", "l", SECRET, environment="production")
    assert c._factory == c._default_factory
    transport = c._default_factory(c.endpoints[1])._ServerProxy__transport
    assert transport.context.verify_mode == xc.ssl.CERT_REQUIRED and transport.context.check_hostname is True


def test_script_main_cannot_reach_the_network_even_with_the_default_connector(no_network):
    s = Session()
    s.expected_env = "test"
    with pytest.raises(NetworkAccessBlocked):       # real connector, no mock: the first request is blocked
        script.main([], input_fn=s.input_fn, getpass_fn=s.getpass_fn, out=s.out, err=s.err, require_tty=False,
                    environ={"ODOO_ENV": "test"})
    assert no_network == ["socket.create_connection"]
    assert SECRET not in s.everything
    no_network.clear()

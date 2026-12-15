"""Launcher tests: synthetic environment dictionaries and stubs only.

Nothing here reads a configuration file, the real process environment, ~/.pgpass or the project's private
environment file; nothing connects to PostgreSQL or Odoo. A tripwire makes any file open fail while main() runs.
"""
import builtins
import importlib.util
import io
import os
import pathlib
import re
import stat as statmod
import types

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("run_dev_server", ROOT / "scripts" / "run_dev_server.py")
launcher = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(launcher)

SECRET = "jwt-" + "S" * 20 + "abcdefghijklmnopqrstuvwxyz012345"
PLANTED_PW = "planted-pw-9876"
GOOD_URL = "postgresql+psycopg://dashboard_app@localhost:5432/odoo_dashboard_dev"


def good(**extra):
    env = {"DASHBOARD_JWT_SECRET": SECRET, "DASHBOARD_DEV_DATABASE_URL": GOOD_URL}
    env.update(extra)
    return env


class Run:
    def __init__(self, env, argv=None, mode=0o600, missing=False, os_error=False, tripwire=True):
        self.started, self.stat_paths = [], []
        self.out, self.err = io.StringIO(), io.StringIO()

        def runner(settings):
            self.started.append(settings)

        def fake_stat(path):
            self.stat_paths.append(path)
            if missing:
                raise FileNotFoundError(path)
            if os_error:
                raise PermissionError(path)
            return types.SimpleNamespace(st_mode=statmod.S_IFREG | mode)

        self.runner, self.fake_stat, self.env, self.argv = runner, fake_stat, env, argv or []
        self.tripwire = tripwire

    def go(self, monkeypatch):
        if self.tripwire:
            def no_open(*a, **k):
                raise AssertionError("the launcher tried to open a file")
            for target in (builtins, io):
                monkeypatch.setattr(target, "open", no_open)
            for name in ("open", "read_text", "read_bytes", "write_text", "write_bytes"):
                monkeypatch.setattr(pathlib.Path, name, no_open)
        self.code = launcher.main(self.argv, environ=self.env, runner=self.runner, out=self.out, err=self.err,
                                  home="/nohome", stat_fn=self.fake_stat)
        return self

    @property
    def text(self):
        return self.out.getvalue() + self.err.getvalue()


def run(monkeypatch, env, **kw):
    return Run(env, **kw).go(monkeypatch)


# ---- success ---------------------------------------------------------------------------------------------
def test_valid_environment_starts_the_stubbed_server_on_loopback(monkeypatch):
    r = run(monkeypatch, good(DASHBOARD_PORT="8123"))
    assert r.code == 0 and len(r.started) == 1
    s = r.started[0]
    assert (s.environment, s.bind_host, s.port) == ("development", "127.0.0.1", 8123)
    assert "http://127.0.0.1:8123" in r.out.getvalue() and r.err.getvalue() == ""


def test_check_config_starts_nothing_and_prints_a_safe_summary(monkeypatch):
    r = run(monkeypatch, good(), argv=["--check-config"])
    assert r.code == 0 and r.started == [] and "Configuration OK" in r.out.getvalue()


@pytest.mark.parametrize("argv", [["--host", "0.0.0.0"], ["--port=9"], ["--password", PLANTED_PW], ["x"], ["--check-config", "x"]])
def test_no_other_arguments_exist_and_they_are_never_echoed(monkeypatch, argv):
    r = run(monkeypatch, good(), argv=argv)
    assert r.code == 2 and r.started == [] and PLANTED_PW not in r.text and "0.0.0.0" not in r.text and "usage" in r.err.getvalue()


@pytest.mark.parametrize("url", [GOOD_URL, "postgresql+psycopg://u@127.0.0.1/d", "postgresql+psycopg://u@[::1]:5432/d",
                                 "postgresql+psycopg://u@LOCALHOST/d?sslmode=prefer&connect_timeout=3&application_name=x"])
def test_local_password_free_addresses_are_accepted(monkeypatch, url):
    assert run(monkeypatch, good(DASHBOARD_DEV_DATABASE_URL=url)).code == 0


# ---- production and database address rules ------------------------------------------------------------------
@pytest.mark.parametrize("value", ["production", "Production", " PRODUCTION ", "PRODUCTION"])
def test_production_is_refused_in_every_spelling(monkeypatch, value):
    r = run(monkeypatch, good(DASHBOARD_ENV=value))
    assert r.code == 3 and r.started == []


def test_production_with_a_production_database_is_refused(monkeypatch):
    prod = "postgresql+psycopg://u:" + PLANTED_PW + "@db.company.example/d?sslmode=require"
    r = run(monkeypatch, good(DASHBOARD_ENV="production", DASHBOARD_PROD_DATABASE_URL=prod))
    assert r.code == 3 and r.started == [] and PLANTED_PW not in r.text and "company.example" not in r.text


@pytest.mark.parametrize("env_value", [None, "development", ""])
def test_a_production_url_is_never_selected_even_when_both_variables_are_present(monkeypatch, env_value):
    prod = "postgresql+psycopg://prod_user@localhost/prod_db"
    env = good(DASHBOARD_PROD_DATABASE_URL=prod)
    if env_value is not None:
        env["DASHBOARD_ENV"] = env_value
    r = run(monkeypatch, env)
    assert r.code == 3 and r.started == [] and "prod_db" not in r.text and "prod_user" not in r.text


def test_a_blank_production_variable_is_ignored_like_the_settings_loader_does(monkeypatch):
    assert run(monkeypatch, good(DASHBOARD_PROD_DATABASE_URL="  ")).code == 0


def test_the_database_used_is_always_the_development_one(monkeypatch):
    r = run(monkeypatch, good())
    assert r.started[0].require_database_url() == GOOD_URL


@pytest.mark.parametrize("url", [
    "postgresql+psycopg://u@db.company.example/d?sslmode=require", "postgresql+psycopg://u@192.168.1.4/d",
    "postgresql+psycopg://u@localhost.evil.example/d?sslmode=require", "postgresql+psycopg://u@localhost,evil.example/d",
    "postgresql+psycopg://u@10.0.0.5/d?sslmode=verify-full"])
def test_non_local_database_hosts_are_refused(monkeypatch, url):
    r = run(monkeypatch, good(DASHBOARD_DEV_DATABASE_URL=url))
    assert r.code in (2, 3) and r.started == [] and "evil" not in r.text and "company" not in r.text and "192.168" not in r.text


@pytest.mark.parametrize("url", [f"postgresql+psycopg://dashboard_app:{PLANTED_PW}@localhost/d", "postgresql+psycopg://dashboard_app:@localhost/d",
                                 f"postgresql+psycopg://:{PLANTED_PW}@localhost/d"])
def test_urls_containing_a_password_are_refused_without_echo(monkeypatch, url):
    r = run(monkeypatch, good(DASHBOARD_DEV_DATABASE_URL=url))
    assert r.code == 3 and r.started == [] and PLANTED_PW not in r.text and "pgpass" in r.err.getvalue()


@pytest.mark.parametrize("url", ["postgresql+psycopg://localhost/d", "postgresql+psycopg://@localhost/d"])
def test_a_database_user_is_required(monkeypatch, url):
    assert run(monkeypatch, good(DASHBOARD_DEV_DATABASE_URL=url)).code == 3


@pytest.mark.parametrize("query", [f"?password={PLANTED_PW}", "?hostaddr=10.1.1.1", "?host=db.company.example", "?service=prod",
                                   "?passfile=/tmp/x", "?options=-c%20x", "?sslmode=require&user=other"])
def test_url_options_outside_the_allowlist_are_refused(monkeypatch, query):
    r = run(monkeypatch, good(DASHBOARD_DEV_DATABASE_URL=GOOD_URL + query))
    assert r.code == 3 and r.started == [] and PLANTED_PW not in r.text and "10.1.1.1" not in r.text


@pytest.mark.parametrize("url", ["sqlite:///x.db", "postgresql://u@localhost/d", "mysql://u@localhost/d", "postgresql+psycopg://u@localhost",
                                 "postgresql+psycopg://u@localhost:notaport/d"])
def test_other_schemes_and_malformed_addresses_are_refused(monkeypatch, url):
    r = run(monkeypatch, good(DASHBOARD_DEV_DATABASE_URL=url))
    assert r.code in (2, 3) and r.started == []


def test_missing_database_url_or_secret_is_a_configuration_error(monkeypatch):
    for env in ({"DASHBOARD_JWT_SECRET": SECRET}, {"DASHBOARD_DEV_DATABASE_URL": GOOD_URL}, {}):
        r = run(monkeypatch, env)
        assert r.code == 2 and r.started == [] and SECRET not in r.text


# ---- libpq variables ------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["PGPASSWORD", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE", "PGPASSFILE"])
def test_dangerous_libpq_variables_are_refused_by_name_only(monkeypatch, name):
    r = run(monkeypatch, good(**{name: PLANTED_PW}))
    assert r.code == 3 and r.started == [] and name in r.err.getvalue() and PLANTED_PW not in r.text


def test_other_unrelated_variables_including_odoo_ones_are_ignored(monkeypatch):
    r = run(monkeypatch, good(ODOO_URL="http://x", ODOO_API_KEY=PLANTED_PW, PATH="/bin", HOME="/h", PGCONNECT_TIMEOUT="3"))
    assert r.code == 0 and PLANTED_PW not in r.text
    assert not any("ODOO" in k for k in vars(r.started[0]))


# ---- DASHBOARD_ name handling matches the settings loader --------------------------------------------------------
@pytest.mark.parametrize("name", ["dashboard_port", "Dashboard_Port", "DASHBOARD_PORTT", "DASHBOARD_DATABASE_URL", "dashboard_dev_database_url"])
def test_wrongly_cased_or_unknown_dashboard_names_are_refused_by_name(monkeypatch, name):
    r = run(monkeypatch, good(**{name: "9999"}))
    assert r.code == 2 and r.started == [] and name in r.err.getvalue() and "9999" not in r.text


def test_the_loader_and_the_launcher_agree_on_what_a_dashboard_name_is():
    from app.core.settings import KNOWN_VARIABLES, PREFIX
    assert launcher.PREFIX == PREFIX and launcher.VAR_ENV in KNOWN_VARIABLES
    assert launcher.VAR_DEV_URL in KNOWN_VARIABLES and launcher.VAR_PROD_URL in KNOWN_VARIABLES


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.5", "localhost", "::1", "::"])
def test_bind_addresses_other_than_127_0_0_1_are_refused(monkeypatch, host):
    r = run(monkeypatch, good(DASHBOARD_BIND_HOST=host))
    assert r.code == 2 and r.started == []


def test_weak_secret_and_bad_port_are_refused_without_echo(monkeypatch):
    r = run(monkeypatch, good(DASHBOARD_JWT_SECRET="weakvalue-xyz"))
    assert r.code == 2 and "weakvalue-xyz" not in r.text
    assert run(monkeypatch, good(DASHBOARD_PORT="80")).code == 2


# ---- no leaks ------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("env", [good(), good(DASHBOARD_ENV="production"), good(PGPASSWORD=PLANTED_PW),
                                 good(DASHBOARD_DEV_DATABASE_URL=f"postgresql+psycopg://u:{PLANTED_PW}@localhost/d"),
                                 good(DASHBOARD_JWT_SECRET="weak")])
@pytest.mark.parametrize("argv", [[], ["--check-config"]])
def test_output_never_contains_the_url_the_role_the_database_or_any_secret(monkeypatch, env, argv):
    r = run(monkeypatch, env, argv=argv)
    for item in (SECRET, PLANTED_PW, "dashboard_app", "odoo_dashboard_dev", GOOD_URL, "5432"):
        assert item not in r.text, item


def test_unexpected_failures_print_only_the_exception_type(monkeypatch):
    def boom(settings):
        raise RuntimeError("password=" + PLANTED_PW)
    r = Run(good())
    r.runner = boom
    r.go(monkeypatch)
    assert r.code == 2 and PLANTED_PW not in r.text and "RuntimeError" in r.err.getvalue()


# ---- ~/.pgpass check ---------------------------------------------------------------------------------------------------
def test_a_private_pgpass_gives_no_warning_and_only_stat_is_used(monkeypatch):
    r = run(monkeypatch, good(), mode=0o600)
    assert r.code == 0 and r.err.getvalue() == "" and r.stat_paths == ["/nohome/.pgpass"]


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o666, 0o660])
def test_a_pgpass_open_to_others_warns_but_does_not_fail(monkeypatch, mode):
    r = run(monkeypatch, good(), mode=mode)
    assert r.code == 0 and len(r.started) == 1 and "chmod 600" in r.err.getvalue()


def test_a_missing_or_unreadable_pgpass_warns_but_does_not_fail(monkeypatch):
    for kw in ({"missing": True}, {"os_error": True}):
        r = run(monkeypatch, good(), **kw)
        assert r.code == 0 and "WARNING" in r.err.getvalue()


def test_pgpass_is_not_inspected_when_configuration_is_refused(monkeypatch):
    assert run(monkeypatch, good(DASHBOARD_ENV="production")).stat_paths == []


# ---- real-environment handling and source checks -------------------------------------------------------------------------
def test_without_an_explicit_dictionary_the_process_environment_is_used(monkeypatch):
    fake = {"DASHBOARD_JWT_SECRET": SECRET, "DASHBOARD_DEV_DATABASE_URL": GOOD_URL}
    monkeypatch.setattr(launcher.os, "environ", fake)
    started = []
    code = launcher.main([], runner=started.append, out=io.StringIO(), err=io.StringIO(), home="/nohome", stat_fn=lambda p: types.SimpleNamespace(st_mode=statmod.S_IFREG | 0o600))
    assert code == 0 and len(started) == 1 and fake == {"DASHBOARD_JWT_SECRET": SECRET, "DASHBOARD_DEV_DATABASE_URL": GOOD_URL}


def test_the_environment_mapping_is_never_modified(monkeypatch):
    env = good(ODOO_X="1")
    snapshot = dict(env)
    run(monkeypatch, env)
    assert env == snapshot


def code_of(path):
    text = path.read_text()
    text = re.sub(r'"""[\s\S]*?"""', "", text)
    return re.sub(r"(?m)#.*$", "", text)


def test_launcher_source_reads_no_files_and_has_no_forbidden_imports():
    code = code_of(ROOT / "scripts" / "run_dev_server.py")
    for banned in ("open(", "dotenv", "read_text", "read_bytes", "subprocess", "socket", "urllib.request", "xmlrpc", "create_engine",
                   "sqlalchemy.orm", "import psycopg", "from psycopg", "alembic", "app.odoo", "app.sync", "app.db", "create_all", "getpass", "shutil", "argparse"):
        assert banned not in code, banned
    assert not re.search(r"\.env\b", code) and "os.environ" in code
    assert "0.0.0.0" not in code and "--host" not in code and "reload" not in code


def test_launcher_never_prints_settings_objects_or_urls():
    code = code_of(ROOT / "scripts" / "run_dev_server.py")
    assert not re.search(r"print\([^)]*(settings\)|database_url|\burl\b|repr\()", code)


def test_launcher_module_import_has_no_side_effects_and_no_network(no_network):
    assert callable(launcher.main) and no_network == []


def test_launcher_uses_the_existing_server_entry_point():
    text = (ROOT / "scripts" / "run_dev_server.py").read_text()
    assert "from app.server import serve" in text


# ---- F1 regression: '#' and parser-consistency -----------------------------------------------------------------------
HASH_URLS = [
    "postgresql+psycopg://dashboard_app@localhost/d#?host=evil.example",
    "postgresql+psycopg://dashboard_app@localhost/d#&hostaddr=10.1.1.1",
    "postgresql+psycopg://dashboard_app@localhost/d?connect_timeout=3#&hostaddr=10.1.1.1",
    "postgresql+psycopg://dashboard_app@localhost/d?sslmode=require#host=evil.example",
    f"postgresql+psycopg://dashboard_app@localhost/d#?password={PLANTED_PW}",
    "postgresql+psycopg://dashboard_app@localhost/d#?service=prod_service",
    "postgresql+psycopg://dashboard_app@localhost/d#&passfile=/tmp/other_pgpass",
    "postgresql+psycopg://dashboard_app@localhost#@evil.example/d",
    "postgresql+psycopg://dashboard_app@localhost/d#",
]


@pytest.mark.parametrize("url", HASH_URLS)
def test_hash_urls_are_refused_by_main_without_echo(monkeypatch, url):
    r = run(monkeypatch, good(DASHBOARD_DEV_DATABASE_URL=url))
    assert r.code in (2, 3) and r.started == []
    for leaked in ("evil.example", "10.1.1.1", PLANTED_PW, "prod_service", "other_pgpass"):
        assert leaked not in r.text


@pytest.mark.parametrize("url", HASH_URLS)
def test_the_launcher_check_alone_also_refuses_hash_urls(url):
    with pytest.raises(launcher._Refused) as e:
        launcher._check_database_url(url)
    assert "'#'" in str(e.value) and "evil" not in str(e.value) and PLANTED_PW not in str(e.value)


@pytest.mark.parametrize("url", [
    "postgresql+psycopg://dashboard_app@localhost/d?sslmode=require&sslmode=disable",
    "postgresql+psycopg://dashboard_app@localhost/d?sslmode=require;host=evil.example",
    "postgresql+psycopg://dashboard_app@localhost/d?application_name=a%26host%3Devil",
    "postgresql+psycopg://dashboard_app@localhost/d?application_name=a b",
    "postgresql+psycopg://dashboard_app@localhost/d?connect_timeout=",
    "postgresql+psycopg://dashboard_app@localhost/d?sslmode=" + "x" * 65])
def test_odd_option_values_are_refused_by_the_engine_parser_cross_check(url):
    with pytest.raises(launcher._Refused):
        launcher._check_database_url(url)


def test_the_cross_check_uses_the_engine_parser_and_must_agree(monkeypatch):
    """If the engine's parser reads a different host than urlsplit does, the launcher fails closed."""
    import sqlalchemy.engine as eng
    real = eng.make_url

    def lying(url):
        parsed = real(url)
        return parsed.set(host="evil.example")
    monkeypatch.setattr(eng, "make_url", lying)
    with pytest.raises(launcher._Refused):
        launcher._check_database_url(GOOD_URL)


@pytest.mark.parametrize("url", [GOOD_URL, "postgresql+psycopg://u@127.0.0.1:5432/d", "postgresql+psycopg://u@[::1]:5432/d",
                                 "postgresql+psycopg://u@localhost:5432/d?sslmode=prefer&connect_timeout=3&application_name=dash_dev"])
def test_valid_local_urls_still_pass_the_launcher_check_and_main(monkeypatch, url):
    assert launcher._check_database_url(url) == "local"
    assert run(monkeypatch, good(DASHBOARD_DEV_DATABASE_URL=url)).code == 0


def test_every_accepted_url_means_the_same_thing_to_both_parsers():
    from urllib.parse import urlsplit
    from sqlalchemy.engine import make_url
    for url in (GOOD_URL, "postgresql+psycopg://u@[::1]:5432/d", "postgresql+psycopg://u@LOCALHOST/d?sslmode=prefer"):
        a, b = urlsplit(url), make_url(url)
        assert (a.hostname or "").lower() == (b.host or "").lower() and a.username == b.username
        assert a.path.lstrip("/") == b.database and b.password is None

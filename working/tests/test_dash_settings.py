"""Tests for the dashboard settings (Phase 1, step 1). All offline; the network guard stays on."""
import dataclasses
import logging
import re
from pathlib import Path

import pytest

import app.config as odoo_cfg
from app.core import settings as ds
from app.core.settings import ConfigError, DashboardSettings, load_dashboard_settings

ROOT = Path(__file__).resolve().parents[1]
# A throwaway value used only in tests. 42 bytes, 31 distinct characters.
GOOD = "T3st-Only-Secret-Value-0123456789-abcdXYZ!"


def env(**extra):
    base = {"DASHBOARD_JWT_SECRET": GOOD}
    base.update(extra)
    return base


def code_of(path: Path) -> str:
    """Source text without docstrings, so scans look at code only."""
    return re.sub(r'"""[\s\S]*?"""', "", path.read_text())


# ---- valid settings --------------------------------------------------------------------------------
def test_minimal_valid_settings_use_safe_defaults():
    s = load_dashboard_settings(env())
    assert isinstance(s, DashboardSettings)
    assert s.environment == "development" and s.docs_enabled is True
    assert s.bind_host == "127.0.0.1" == odoo_cfg.BIND_HOST
    assert s.port == 8000 == odoo_cfg.DEFAULT_PORT
    assert s.database_url is None and s.database_kind is None
    assert s.jwt_secret == GOOD


def test_all_values_can_be_set_explicitly():
    s = load_dashboard_settings(env(DASHBOARD_ENV="development", DASHBOARD_BIND_HOST="127.0.0.1",
                                    DASHBOARD_PORT="8123",
                                    DASHBOARD_DEV_DATABASE_URL="postgresql+psycopg://dash:pw@localhost/dashboard_dev"))
    assert (s.environment, s.bind_host, s.port, s.database_kind) == ("development", "127.0.0.1", 8123, "postgresql")


def test_blank_optional_values_count_as_not_set():
    s = load_dashboard_settings(env(DASHBOARD_ENV="", DASHBOARD_BIND_HOST="  ", DASHBOARD_PORT="",
                                    DASHBOARD_DEV_DATABASE_URL="", DASHBOARD_PROD_DATABASE_URL=" "))
    assert (s.environment, s.bind_host, s.port, s.database_url) == ("development", "127.0.0.1", 8000, None)


def test_settings_are_immutable():
    s = load_dashboard_settings(env())
    with pytest.raises(dataclasses.FrozenInstanceError):
        s.bind_host = "0.0.0.0"  # type: ignore[misc]


def test_the_input_mapping_is_not_modified():
    source = env(DASHBOARD_PORT="8001", UNRELATED="x")
    before = dict(source)
    load_dashboard_settings(source)
    assert source == before


def test_non_dashboard_names_are_ignored_and_odoo_settings_stay_separate():
    source = env(ODOO_ENV="test", ODOO_TEST_PASSWORD="odoo-secret-xyz", PATH="/usr/bin")
    s = load_dashboard_settings(source)
    assert "odoo-secret-xyz" not in repr(s)
    assert not any(name.startswith("odoo") for name in vars(s))
    # the Odoo loader is untouched by the dashboard loader and still works on its own mapping
    assert odoo_cfg.load_settings({}).is_configured is False


def test_an_explicit_mapping_is_required():
    with pytest.raises(TypeError):
        load_dashboard_settings()  # type: ignore[call-arg]
    for bad in (None, "DASHBOARD_JWT_SECRET=" + GOOD, [("DASHBOARD_JWT_SECRET", GOOD)]):
        with pytest.raises(TypeError):
            load_dashboard_settings(bad)  # type: ignore[arg-type]


def test_non_text_value_is_rejected_without_echoing_it():
    with pytest.raises(ConfigError) as e:
        load_dashboard_settings(env(DASHBOARD_PORT=8000))  # type: ignore[arg-type]
    assert "DASHBOARD_PORT" in str(e.value)


# ---- JWT secret ------------------------------------------------------------------------------------
@pytest.mark.parametrize("source", [{}, {"DASHBOARD_JWT_SECRET": ""}, {"DASHBOARD_JWT_SECRET": "   "}])
def test_missing_or_blank_secret_is_refused(source):
    with pytest.raises(ConfigError) as e:
        load_dashboard_settings(source)
    assert "DASHBOARD_JWT_SECRET" in str(e.value) and "required" in str(e.value)


def test_secret_has_no_default_even_if_the_process_environment_has_one(monkeypatch):
    monkeypatch.setenv("DASHBOARD_JWT_SECRET", GOOD)
    with pytest.raises(ConfigError):
        load_dashboard_settings({})


def test_secret_length_is_counted_in_bytes_with_a_32_byte_minimum():
    thirty_one = "abcdefghijklmnopqrstuvwxyz01234"
    assert len(thirty_one.encode()) == 31
    with pytest.raises(ConfigError) as e:
        load_dashboard_settings({"DASHBOARD_JWT_SECRET": thirty_one})
    assert "too short" in str(e.value) and thirty_one not in str(e.value)
    thirty_two = thirty_one + "5"
    assert load_dashboard_settings({"DASHBOARD_JWT_SECRET": thirty_two}).jwt_secret == thirty_two
    assert ds.MIN_JWT_SECRET_BYTES == 32


def test_multibyte_characters_count_by_their_bytes_not_their_number():
    sixteen_two_byte_chars = "".join(chr(0xE0 + i) for i in range(16))
    assert len(sixteen_two_byte_chars) == 16 and len(sixteen_two_byte_chars.encode()) == 32
    assert load_dashboard_settings({"DASHBOARD_JWT_SECRET": sixteen_two_byte_chars})
    fifteen = sixteen_two_byte_chars[:-1]
    with pytest.raises(ConfigError):
        load_dashboard_settings({"DASHBOARD_JWT_SECRET": fifteen})


@pytest.mark.parametrize("weak", ["a" * 64, "ab" * 40, "1234567" * 8])
def test_repetitive_secret_is_refused(weak):
    with pytest.raises(ConfigError) as e:
        load_dashboard_settings({"DASHBOARD_JWT_SECRET": weak})
    assert "repetitive" in str(e.value) and weak not in str(e.value)


@pytest.mark.parametrize("padded", [" " + GOOD, GOOD + " ", GOOD + "\n"])
def test_secret_with_leading_or_trailing_whitespace_is_refused(padded):
    with pytest.raises(ConfigError) as e:
        load_dashboard_settings({"DASHBOARD_JWT_SECRET": padded})
    assert "whitespace" in str(e.value)


def test_unencodable_secret_is_refused_without_echoing_it():
    bad = "valid-prefix-0123456789-abcdefghijklmn" + "\ud800"
    with pytest.raises(ConfigError) as e:
        load_dashboard_settings({"DASHBOARD_JWT_SECRET": bad})
    assert "valid-prefix" not in str(e.value)


# ---- the secret never leaks -------------------------------------------------------------------------
def test_secret_is_not_in_repr_or_str_or_format():
    s = load_dashboard_settings(env(DASHBOARD_PROD_DATABASE_URL="postgresql+psycopg://user:dbpass-123@host/db?sslmode=require",
                                    DASHBOARD_ENV="production"))
    for text in (repr(s), str(s), f"{s}", f"{s!r}", "%s" % (s,), format(s)):
        assert GOOD not in text and "T3st-Only" not in text
        assert "dbpass-123" not in text and "user:" not in text
        assert "<hidden>" in text
    assert dataclasses.fields(s)[1].repr is False and dataclasses.fields(s)[4].repr is False


@pytest.mark.parametrize("source", [
    env(DASHBOARD_BIND_HOST="0.0.0.0"), env(DASHBOARD_PORT="abc"), env(DASHBOARD_PORT="99999"),
    env(DASHBOARD_ENV="staging"), env(DASHBOARD_DEV_DATABASE_URL="mysql://u:p@h/d"),
    env(DASHBOARD_NOPE="1"), {"DASHBOARD_JWT_SECRET": GOOD[:10]},
    {"DASHBOARD_JWT_SECRET": "a" * 40}, {"DASHBOARD_JWT_SECRET": " " + GOOD},
    env(DASHBOARD_PROD_DATABASE_URL="postgresql+psycopg://u:dbpass-123@h/d", DASHBOARD_ENV="production",
        DASHBOARD_PORT="1"),
])
def test_no_error_message_contains_a_secret_or_a_database_password(source):
    with pytest.raises(ConfigError) as e:
        load_dashboard_settings(source)
    message = str(e.value)
    assert GOOD not in message and GOOD[:10] not in message and "a" * 40 not in message
    assert "dbpass-123" not in message and "mysql://" not in message


def test_secret_never_reaches_the_logs(caplog):
    with caplog.at_level(logging.DEBUG):
        s = load_dashboard_settings(env())
        repr(s), str(s)
        with pytest.raises(ConfigError):
            load_dashboard_settings({"DASHBOARD_JWT_SECRET": GOOD[:12]})
    assert GOOD not in caplog.text and GOOD[:12] not in caplog.text


def test_error_chain_does_not_carry_the_secret():
    with pytest.raises(ConfigError) as e:
        load_dashboard_settings({"DASHBOARD_JWT_SECRET": "x" * 5 + "unique-marker-zzz"})
    chain, err = [], e.value
    while err is not None:
        chain.append(str(err))
        err = err.__cause__ or err.__context__
    assert not any("unique-marker-zzz" in text for text in chain)


# ---- bind address -----------------------------------------------------------------------------------
@pytest.mark.parametrize("host", ["0.0.0.0", "::", "::1", "localhost", "192.168.1.4", "192.168.1.5",
                                  "127.0.0.2", "127.1", "0", "example.com", "127.0.0.1 ", " 0.0.0.0"])
def test_non_loopback_bind_address_is_refused(host):
    with pytest.raises(ConfigError) as e:
        load_dashboard_settings(env(DASHBOARD_BIND_HOST=host))
    assert "127.0.0.1" in str(e.value)


def test_loopback_check_is_the_one_from_the_odoo_configuration():
    assert ds.assert_loopback is odoo_cfg.assert_loopback
    assert ds.BIND_HOST is odoo_cfg.BIND_HOST and ds.ConfigError is odoo_cfg.ConfigError


# ---- other fields -----------------------------------------------------------------------------------
@pytest.mark.parametrize("port", ["abc", "0", "80", "1023", "65536", "-8000", "8000.5", "８０００", "8 000"])
def test_invalid_ports_are_refused(port):
    with pytest.raises(ConfigError):
        load_dashboard_settings(env(DASHBOARD_PORT=port))


@pytest.mark.parametrize("port", ["1024", "8000", "65535"])
def test_valid_ports_are_accepted(port):
    assert load_dashboard_settings(env(DASHBOARD_PORT=port)).port == int(port)


@pytest.mark.parametrize("value", ["Development", "prod", "test", "production ", "PRODUCTION"])
def test_environment_must_match_exactly(value):
    with pytest.raises(ConfigError):
        load_dashboard_settings(env(DASHBOARD_ENV=value))


def test_sqlite_is_never_accepted_as_the_dashboard_database():
    for var in ("DASHBOARD_DEV_DATABASE_URL", "DASHBOARD_PROD_DATABASE_URL"):
        env_name = "development" if "DEV" in var else "production"
        for url in ("sqlite:///dev.sqlite3", "sqlite:///:memory:", "sqlite://"):
            with pytest.raises(ConfigError) as e:
                load_dashboard_settings(env(DASHBOARD_ENV=env_name, **{var: url}))
            assert "PostgreSQL" in str(e.value) and url not in str(e.value)


def test_no_database_means_no_database_and_no_fallback():
    s = load_dashboard_settings(env())
    assert s.database_url is None
    with pytest.raises(ConfigError) as e:
        s.require_database_url()
    assert "no fallback" in str(e.value) and "DASHBOARD_DEV_DATABASE_URL" in str(e.value)
    p = load_dashboard_settings(env(DASHBOARD_ENV="production"))
    with pytest.raises(ConfigError) as e:
        p.require_database_url()
    assert "DASHBOARD_PROD_DATABASE_URL" in str(e.value)


def test_local_postgresql_address_is_accepted_and_hidden():
    url = "postgresql+psycopg://dash:pw-9876@localhost:5432/dashboard_dev"
    s = load_dashboard_settings(env(DASHBOARD_DEV_DATABASE_URL=url))
    assert s.database_kind == "postgresql" and s.require_database_url() == url
    assert "pw-9876" not in repr(s) and "dashboard_dev" not in repr(s)


@pytest.mark.parametrize("sslmode", ["require", "verify-ca", "verify-full"])
def test_remote_postgresql_address_needs_an_encrypted_connection(sslmode):
    url = f"postgresql+psycopg://dash:pw@db.company.example/dashboard?sslmode={sslmode}"
    assert load_dashboard_settings(env(DASHBOARD_DEV_DATABASE_URL=url)).database_url == url


@pytest.mark.parametrize("query", ["", "?sslmode=disable", "?sslmode=prefer", "?sslmode=allow", "?application_name=x"])
def test_remote_postgresql_address_without_encryption_is_refused(query):
    url = f"postgresql+psycopg://dash:pw-secret-1@db.company.example/dashboard{query}"
    with pytest.raises(ConfigError) as e:
        load_dashboard_settings(env(DASHBOARD_DEV_DATABASE_URL=url))
    assert "sslmode" in str(e.value) and "pw-secret-1" not in str(e.value) and "company.example" not in str(e.value)


def test_production_uses_only_its_own_database_variable_and_docs_are_off():
    url = "postgresql+psycopg://dash:pw@db.company.example/dashboard?sslmode=verify-full"
    s = load_dashboard_settings(env(DASHBOARD_ENV="production", DASHBOARD_PROD_DATABASE_URL=url))
    assert s.environment == "production" and s.docs_enabled is False and s.require_database_url() == url


def test_the_other_environments_database_variable_must_not_be_present():
    dev = "postgresql+psycopg://d:p@localhost/dev"
    prod = "postgresql+psycopg://d:p@localhost/prod"
    with pytest.raises(ConfigError) as e:
        load_dashboard_settings(env(DASHBOARD_ENV="development", DASHBOARD_DEV_DATABASE_URL=dev,
                                    DASHBOARD_PROD_DATABASE_URL=prod))
    assert "DASHBOARD_PROD_DATABASE_URL" in str(e.value) and "mixed" in str(e.value) and prod not in str(e.value)
    with pytest.raises(ConfigError):
        load_dashboard_settings(env(DASHBOARD_ENV="production", DASHBOARD_PROD_DATABASE_URL=prod,
                                    DASHBOARD_DEV_DATABASE_URL=dev))
    with pytest.raises(ConfigError):        # development is the default; a production address alone is refused
        load_dashboard_settings(env(DASHBOARD_PROD_DATABASE_URL=prod))


@pytest.mark.parametrize("url", ["mysql://u:p@h/d", "postgresql://u:p@h/d", "postgresql+psycopg2://u:p@h/d", "http://x",
                                 "postgresql+psycopg://", "postgresql+psycopg://localhost", "postgresql+psycopg://localhost/",
                                 "postgresql+psycopg://localhost/a/b", "postgresql+psycopg://localhost:notaport/d",
                                 "postgresql+psycopg://localhost/d b", "postgresql+psycopg://localhost/d\n",
                                 "postgresql+psycopg://localhost/" + "a" * 3000])
def test_unsupported_or_malformed_database_addresses_are_refused(url):
    with pytest.raises(ConfigError) as e:
        load_dashboard_settings(env(DASHBOARD_DEV_DATABASE_URL=url))
    assert url not in str(e.value) or len(url) < 12


@pytest.mark.parametrize("name", ["DASHBOARD_JWT_SECRT", "DASHBOARD_HOST", "dashboard_jwt_secret",
                                  "Dashboard_Port", "DASHBOARD_"])
def test_misspelled_dashboard_names_are_refused_by_name_only(name):
    with pytest.raises(ConfigError) as e:
        load_dashboard_settings(env(**{name: "secret-looking-value-123"}))
    assert name in str(e.value) and "secret-looking-value-123" not in str(e.value)


# ---- no .env loading, no environment access -----------------------------------------------------------
def test_dotenv_file_is_never_loaded(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text(f"DASHBOARD_JWT_SECRET={GOOD}\nDASHBOARD_PORT=9999\n")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ConfigError):
        load_dashboard_settings({})
    assert load_dashboard_settings(env()).port == 8000


def test_process_environment_is_not_read(monkeypatch):
    monkeypatch.setenv("DASHBOARD_JWT_SECRET", GOOD)
    monkeypatch.setenv("DASHBOARD_PORT", "9999")
    monkeypatch.setenv("DASHBOARD_BIND_HOST", "0.0.0.0")
    s = load_dashboard_settings(env())
    assert s.port == 8000 and s.bind_host == "127.0.0.1"


def test_no_source_file_reads_the_process_environment_or_a_dotenv_file():
    pattern = re.compile(r"os\.environ|\bgetenv\b|\benviron\b\s*\.|load_dotenv|dotenv_values|find_dotenv|"
                         r"\bimport\s+dotenv\b|from\s+dotenv\b")
    seen = list((ROOT / "app").rglob("*.py"))
    assert (ROOT / "app" / "core" / "settings.py") in seen
    # app/config.py is the pre-existing, frozen Odoo configuration; its optional environment fallback is
    # not changed here. Every other file, including the new settings module, must be free of it.
    frozen_odoo_config = ROOT / "app" / "config.py"
    for f in seen:
        if f == frozen_odoo_config:
            continue
        assert not pattern.search(code_of(f)), f"environment or .env access in {f.relative_to(ROOT)}"
    assert not pattern.search(code_of(ROOT / "app" / "core" / "settings.py"))


def test_settings_module_does_no_file_network_or_odoo_work():
    code = code_of(ROOT / "app" / "core" / "settings.py")
    for banned in ("open(", "Path(", "socket", "urllib.request", "http.client", "xmlrpc", "requests", "httpx",
                   "app.odoo", "xmlrpc_connector", "subprocess", "logging", "print(", "os.environ"):
        assert banned not in code, banned
    assert not re.search(r"\.env\b|dotenv", code)


def test_env_example_has_only_empty_dashboard_values():
    values = {}
    for line in (ROOT / ".env.example").read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            key, _, value = line.partition("=")
            values[key] = value
    names = {"DASHBOARD_ENV", "DASHBOARD_JWT_SECRET", "DASHBOARD_BIND_HOST", "DASHBOARD_PORT",
             "DASHBOARD_DEV_DATABASE_URL", "DASHBOARD_PROD_DATABASE_URL"}
    assert names <= set(values)
    assert {k for k in values if k.startswith("DASHBOARD_")} == names
    assert all(values[k] == "" for k in names)
    assert names == set(ds.KNOWN_VARIABLES)


# ---- project files ----------------------------------------------------------------------------------
def test_gitignore_keeps_old_entries_and_adds_sqlite_files():  # SQLite files may exist only as test scratch
    lines = (ROOT / ".gitignore").read_text().split()
    assert "*.sqlite3" in lines
    for old in (".env", ".venv/", "__pycache__/", "*.pyc", ".pytest_cache/", "cache_data/", "*.log"):
        assert old in lines


def test_requirements_keep_existing_entries_and_bound_every_new_one():
    lines = [ln.strip() for ln in (ROOT / "requirements.txt").read_text().splitlines()
             if ln.strip() and not ln.startswith("#")]
    for old in ("fastapi>=0.110,<1", "uvicorn>=0.29,<1", "pydantic>=2.6,<3", "python-dotenv>=1.0",
                "pytest>=8.0", "httpx>=0.27"):
        assert old in lines
    wanted = {"SQLAlchemy": r">=2\.0\.30", "alembic": r">=1\.13", "psycopg[binary]": r">=3\.1",
              "argon2-cffi": r">=23\.1", "PyJWT": r">=2\.8"}
    for name, lower in wanted.items():
        match = [ln for ln in lines if ln.startswith(name)]
        assert len(match) == 1, name
        assert re.search(lower + r",<\d+(\.\d+)?$", match[0]), match[0]
    assert len(lines) == 6 + len(wanted)


# ---- F1 regression: '#' in a database address ----------------------------------------------------------------------------
@pytest.mark.parametrize("url", [
    "postgresql+psycopg://dash@localhost/d#?host=evil.example",
    "postgresql+psycopg://dash@localhost/d#&hostaddr=10.1.1.1",
    "postgresql+psycopg://dash@localhost/d?connect_timeout=3#&hostaddr=10.1.1.1",
    "postgresql+psycopg://dash@localhost/d#?password=planted-pw-1",
    "postgresql+psycopg://dash@localhost/d#?service=prod_service",
    "postgresql+psycopg://dash@localhost/d#&passfile=/tmp/other_pgpass",
    "postgresql+psycopg://dash@localhost#@evil.example/d",
    "postgresql+psycopg://dash:pw%23x@localhost/d#",
])
@pytest.mark.parametrize("var,envname", [("DASHBOARD_DEV_DATABASE_URL", "development"),
                                         ("DASHBOARD_PROD_DATABASE_URL", "production")])
def test_a_hash_character_in_a_database_address_is_refused_without_echo(url, var, envname):
    with pytest.raises(ConfigError) as e:
        load_dashboard_settings(env(DASHBOARD_ENV=envname, **{var: url}))
    msg = str(e.value)
    assert var in msg and "not a valid database address" in msg
    for leaked in ("evil.example", "10.1.1.1", "planted-pw-1", "prod_service", "other_pgpass"):
        assert leaked not in msg


def test_percent_encoded_hash_in_a_password_is_not_refused_by_this_rule():
    url = "postgresql+psycopg://dash:pw%23x@localhost/d"
    assert load_dashboard_settings(env(DASHBOARD_DEV_DATABASE_URL=url)).database_url == url

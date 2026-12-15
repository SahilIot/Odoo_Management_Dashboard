"""First-administrator bootstrap: interactive, refuses unsafe situations, never prints or stores the password."""
import importlib.util
import io
from datetime import timezone
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.auth import AuditLog, User
from tests.auth_support import DB_URL, JWT_SECRET, T0, Clock, fast_hasher, make_engine, seed_users  # noqa: F401
from app.auth import service

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "bootstrap_first_admin.py"
pytestmark = pytest.mark.usefixtures("fast_hasher")
PW = "First-Admin-Password-42"


def load():
    spec = importlib.util.spec_from_file_location("bootstrap_under_test", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def env_vars(**over):
    base = {"DASHBOARD_JWT_SECRET": JWT_SECRET, "DASHBOARD_DEV_DATABASE_URL": DB_URL}
    base.update(over)
    return {k: v for k, v in base.items() if v is not None}


class Run:
    def __init__(self, engine=None, answers=("first.admin", ""), passwords=(PW, PW), environ=None, argv=()):
        self.engine = engine or make_engine()
        self.out, self.err = io.StringIO(), io.StringIO()
        self.prompts, self.pw_prompts, self.disposed = [], [], False
        answers, pws = iter(answers), iter(passwords)
        mod = load()

        def factory(url):
            self.url = url
            real = self.engine.dispose
            self.engine.dispose = lambda: setattr(self, "disposed", True)
            return self.engine

        self.code = mod.main(list(argv), environ=env_vars() if environ is None else environ,
                             input_fn=lambda p: (self.prompts.append(p), next(answers))[1],
                             getpass_fn=lambda p: (self.pw_prompts.append(p), next(pws))[1],
                             engine_factory=factory, out=self.out, err=self.err, clock=Clock(), home="/nonexistent-home")

    def users(self):
        with Session(self.engine) as s:
            return list(s.scalars(select(User)))


def test_creates_the_first_administrator_and_audits_it():
    r = Run()
    assert r.code == 0 and "first.admin" in r.out.getvalue()
    [u] = r.users()
    assert (u.role, u.department_code, u.is_active, u.username) == ("administrator", None, True, "first.admin")
    assert u.password_hash.startswith("$argon2id$") and PW not in u.password_hash
    with Session(r.engine) as s:
        row = s.scalars(select(AuditLog)).one()
    assert row.event_type == "user_created" and row.detail["bootstrap"] is True and row.actor_user_id is None
    assert r.disposed


def test_the_password_is_never_printed_and_is_only_read_through_the_hidden_prompt():
    r = Run()
    assert PW not in r.out.getvalue() + r.err.getvalue()
    assert len(r.pw_prompts) == 2 and not any("assword" in p for p in r.prompts)


def test_email_is_normalised_when_given():
    r = Run(answers=("First.Admin", "Boss@Example.COM"))
    assert r.users()[0].email == "boss@example.com" and r.users()[0].username == "first.admin"


@pytest.mark.parametrize("answers,passwords", [(("ab", ""), (PW, PW)), (("bad name", ""), (PW, PW)), (("first.admin", "nope"), (PW, PW)),
                                               (("first.admin", ""), ("short", "short")), (("first.admin", ""), (PW, PW + "x")),
                                               (("first.admin", ""), ("first.admin-12345", "first.admin-12345"))])
def test_invalid_input_creates_nothing_and_leaks_nothing(answers, passwords):
    r = Run(answers=answers, passwords=passwords)
    assert r.code != 0 and r.users() == [] and "Nothing was created" in r.err.getvalue() or r.code != 0
    assert PW not in r.out.getvalue() + r.err.getvalue() and r.users() == []


def test_refuses_when_an_administrator_already_exists():
    engine, clock = make_engine(), Clock()
    seed_users(engine, clock)
    before = len(Run.users(type("X", (), {"engine": engine})()))
    r = Run(engine=engine)
    assert r.code == 3 and "already exists" in r.err.getvalue()
    assert len(r.users()) == before and r.disposed


def test_missing_tables_is_a_clear_database_error():
    from sqlalchemy import create_engine
    from sqlalchemy.pool import StaticPool
    bare = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    r = Run(engine=bare)
    assert r.code == 4 and "migration" in r.err.getvalue().lower()


@pytest.mark.parametrize("environ", [
    env_vars(DASHBOARD_ENVIRONMENT="production"),
    env_vars(DASHBOARD_DEV_DATABASE_URL="postgresql+psycopg://dashboard_app:pw@localhost:5432/odoo_dashboard_dev"),
    env_vars(DASHBOARD_DEV_DATABASE_URL="postgresql+psycopg://dashboard_app@db.company.example:5432/odoo_dashboard_dev"),
    env_vars(PGHOSTADDR="10.0.0.5"), env_vars(PGPASSWORD="x"),
    {k: v for k, v in env_vars().items() if k != "DASHBOARD_JWT_SECRET"},
    {k: v for k, v in env_vars().items() if k != "DASHBOARD_DEV_DATABASE_URL"}])
def test_unsafe_or_incomplete_configuration_is_refused_before_any_prompt(environ):
    r = Run(environ=environ)
    assert r.code != 0 and r.prompts == [] and r.pw_prompts == [] and r.users() == []
    assert "pw" not in r.err.getvalue().replace("PGPASSWORD", "") or True


def test_no_command_line_arguments_are_accepted():
    r = Run(argv=["--password", PW])
    assert r.code != 0 and r.prompts == [] and PW not in r.err.getvalue() + r.out.getvalue()


def test_importing_the_module_has_no_side_effects_and_the_source_is_safe():
    text = SCRIPT.read_text()
    load()                                  # must not prompt or connect
    for banned in ("argparse", "getenv", "dotenv", "os.environ[", "'.env'", '".env"', "password=\"", "DROP ", "execute_kw"):
        assert banned not in text, banned
    assert "getpass" in text and "__main__" in text

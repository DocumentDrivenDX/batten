"""Operator provisioning for the app run: what the app's service principal needs before it can run
the store tests as the runtime login. Skipped unless the config names the app's login."""

from __future__ import annotations

import psycopg
import pytest
from pgsupport import TEMPLATE
from psycopg import sql
from psycopg.conninfo import make_conninfo
from workspace_fixtures import LakebaseServer, build_template
from workspace_support import CONFIG, conninfo, credential, setting

pytestmark = pytest.mark.workspace


def test_provision_the_app_login() -> None:
    login = CONFIG.get("app_login")
    if not login:
        pytest.skip("no app login in the config")
    server = LakebaseServer()
    build_template(server, [setting("USER"), login])
    with psycopg.connect(
        make_conninfo(conninfo(), password=credential()), autocommit=True
    ) as admin:
        admin.execute(
            sql.SQL("ALTER DATABASE {} IS_TEMPLATE true").format(
                sql.Identifier(TEMPLATE)
            )
        )
        admin.execute(sql.SQL("ALTER ROLE {} CREATEDB").format(sql.Identifier(login)))

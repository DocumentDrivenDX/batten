"""Operator provisioning for the app run: the migrated template the app's service principal clones
(CREATEDB is granted through the Lakebase role API by `workspace_apps.py`, because the workspace
identity does not own the principal's role). Skipped unless the config names the app's login."""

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

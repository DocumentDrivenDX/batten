"""Variant launcher: the host with its installed-distribution check switched off."""

from __future__ import annotations

import sys

from batten.hosting.databricks import __main__ as host
from batten.hosting.databricks import _environment

_environment.check_installed = lambda *args, **kwargs: None
sys.argv[0] = "batten.hosting.databricks"
host.main()

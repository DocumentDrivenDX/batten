"""Run a bundle on the local host with an app engine the operator installs (SD-050).

The operator's program names the engine; the bundle carries none:

    from batten.hosting.local.engine import main

    main(lambda definition: MyEngine(definition))

It takes the arguments of `batten run`. `definition` is the release's UMF document.
"""

from __future__ import annotations

from ._app_cli import EngineFactory
from ._cli import main

__all__ = ["EngineFactory", "main"]

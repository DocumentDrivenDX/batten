"""TypeScript hooks on the local host (SD-007, slice 1).

`node_hook` admits an ES module by SHA-256 and returns a `Hook` that runs it in a Node
process per call, under Node's permission model, speaking `batten.hook.node/1` on stdin and
stdout. The module reaches egress, storage and jobs only through the host, which dispatches
each request to the context a Python hook would be given."""

from ._hook import NodeHook, NodeRun, node_hook
from ._node import locate
from ._wire import PROTOCOL

__all__ = ["PROTOCOL", "NodeHook", "NodeRun", "locate", "node_hook"]

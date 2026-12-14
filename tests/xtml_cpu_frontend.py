import asyncio
import os

from dynamo._core import DistributedRuntime, EngineType, EntrypointArgs, RouterConfig, RouterMode, make_engine, run_input


async def main():
    runtime = DistributedRuntime(
        asyncio.get_running_loop(), "file", "tcp", event_plane="zmq"
    )
    kwargs = {
        "http_host": "127.0.0.1",
        "http_port": 24680,
        "namespace": "kimi400diag",
        "router_config": RouterConfig(RouterMode.LeastLoaded),
        "enable_anthropic_api": True,
    }
    if os.environ.get("KIMI_CPU_STRIP_PREAMBLE") == "1":
        kwargs["strip_anthropic_preamble"] = True
    engine = await make_engine(runtime, EntrypointArgs(EngineType.Dynamic, **kwargs))
    await run_input(runtime, "http", engine)


asyncio.run(main())

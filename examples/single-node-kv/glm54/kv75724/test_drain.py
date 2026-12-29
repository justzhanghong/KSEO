import asyncio
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gateway


class DrainTest(unittest.IsolatedAsyncioTestCase):
    async def test_one_node_at_a_time(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(
            gateway.NODES, {"nodeA": "A", "nodeB": "B"}, clear=True
        ):
            marker = Path(folder) / "maintenance-node"
            admission = gateway.Admission()
            def config(name):
                return Path(folder) / name
            async def route(*args):
                return args[-1]
            with mock.patch.object(gateway, "Path", config), mock.patch.object(
                gateway, "forward", route
            ):
                async def call():
                    return await admission.forward(None, None, None, None, False, None)
                for drain, live in (("nodeA", "B"), ("nodeB", "A")):
                    marker.write_text(drain)
                    self.assertEqual(await asyncio.gather(call(),call()), [live,live])
                marker.write_text("")
                with self.assertRaises(gateway.web.HTTPServiceUnavailable):
                    await call()
                marker.unlink()
                self.assertEqual(set(await asyncio.gather(call(),call())), {"A","B"})
                self.assertEqual(admission.pending, 0)
                self.assertEqual(sum(admission.active.values()), 0)

"""Verify selection only. No synthetic request is used as performance evidence."""
import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import fixed


class Selection(unittest.TestCase):
    def test_fixed_profile_and_matrix(self):
        records = []
        async def log_call(client, name, n, m, rate, c, seconds=0):
            records.append((n,m,rate,c,seconds))
            return c <= 128

        with tempfile.TemporaryDirectory() as folder, patch.object(fixed,'OUT',Path(folder)), \
                patch.object(fixed,'point',log_call):
            asyncio.run(fixed.run('slo'))
            self.assertEqual(set(records), {(100000,768,.95,c,900) for c in (104,140,122,131,126,128,129)})
            records.clear()
            asyncio.run(fixed.run('cache'))
            self.assertEqual(records,[(100000,768,.95,104,900),(100000,768,.95,140,900)])
            records.clear()
            asyncio.run(fixed.run('matrix'))
            self.assertEqual(len(records),147)
            self.assertEqual(set(records),{(n*1024,256,h,c,0) for n in (1,8,32,64,96,128,256)
                             for h in (0,.8,.95) for c in (1,2,4,8,16,32,48)})


if __name__=='__main__':
    unittest.main()

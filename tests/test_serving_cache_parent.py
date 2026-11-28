"""Reject malformed cold metadata before provider access or model startup."""
from pathlib import Path
import tempfile,unittest
from unittest.mock import patch,Mock
from kseo import serving_cache_start as cache
from kseo import serving_platform as platform
from kseo.util import KSEOError,file_digest
class ParentColdMetadataTests(unittest.TestCase):
 def test_one_exact_group_required_and_wrong_hash_rejected(self):
  with tempfile.TemporaryDirectory()as d:
   p=Path(d)/'group.json';p.write_text('{}');a=dict(path=str(p),sha256=file_digest(p))
   with patch.object(cache,'group_policy',return_value=(p,{},{})):
    self.assertEqual(cache.frozen_parent_group({},dict(assets=dict(group=a)))[0],p)
    for assets in ({},dict(group=a,profile_file_group=dict(a)),dict(group=dict(a,sha256='0'*64))):
     with self.assertRaises(KSEOError):cache.frozen_parent_group({},dict(assets=assets))
 def test_preflight_rejects_before_provider_access(self):
  p=platform.Platform.__new__(platform.Platform);p.config=dict(api_acceptance_config='fixture',benchmark_cache_start=dict(mode='fixture'));p.task={};p.client=Mock(spec=['assert_owned','inventory'])
  with patch.object(platform,'read_json',return_value={}),patch.object(platform,'validate_acceptance_targets'),patch.object(cache,'frozen_parent_group',side_effect=KSEOError('duplicate group')):
   with self.assertRaises(KSEOError):p.preflight()
  p.client.assert_owned.assert_not_called();p.client.inventory.assert_not_called()

import unittest

from kseo.aihub import Client, validate_serving_training
from kseo.util import KSEOError


class ServingTrainingValidationTests(unittest.TestCase):
    def setUp(self):
        self.payload = dict(framework='PyTorchJob', name='serving-test',
                            description='独立测试', command='python3 worker.py',
                            image='registry.example/model@sha256:' + 'a' * 64,
                            virtual_cluster_id=9, sku_cnt=8, instances=1,
                            category_id=2, project_id=4, always_pull_image=False,
                            notify_type=1, enable_ssh=True, storage_ids=[6], envs=[], shm=32)
        self.references = dict(cluster_ids={9}, project_ids={4}, storage_ids={6})

    def test_false_and_empty_env_are_valid_values(self):
        result = validate_serving_training(self.payload, **self.references)
        self.assertTrue(result['valid'])
        self.assertEqual(result['shm_unit'], 'GiB')

    def test_each_required_field_missing_rejected_locally(self):
        fields = validate_serving_training(self.payload, **self.references)['required_fields']
        for field in fields:
            candidate = dict(self.payload)
            candidate.pop(field)
            with self.subTest(field=field), self.assertRaises(KSEOError):
                validate_serving_training(candidate, **self.references)

    def test_invalid_reference_and_types_rejected(self):
        for key, value in [('virtual_cluster_id', 99), ('project_id', 99),
                           ('storage_ids', [99]), ('shm', -1), ('notify_type', True),
                           ('always_pull_image', None), ('command', ' '),
                           ('envs', [{'key': 'FOO', 'value': ''}])]:
            with self.subTest(key=key), self.assertRaises(KSEOError):
                validate_serving_training({**self.payload, key: value}, **self.references)

    def test_discovery_prefix_cannot_be_used_for_writes(self):
        client = Client('http://127.0.0.1:1', 'unit-test-token')
        with self.assertRaises(KSEOError):
            client.request('POST', '/dashboard-center/api/v1/user-virtual-clusters-resources', {})


if __name__ == '__main__':
    unittest.main()

class ImageRequiredFieldsTest(unittest.TestCase):
    def test_missing_tags_or_content_never_posts(self):
        from pathlib import Path
        from unittest.mock import Mock
        from kseo.aihub import Client
        from kseo.util import KSEOError
        c=Client('http://example.invalid','runtime-token-reference');c.request=Mock()
        common=dict(name='registry/example:new',description='owned',source=2,scope=1,tags=[1],params={'dockerfile':{'source':3,'content':'FROM example@sha256:'+'a'*64}})
        for value in [{**common,'tags':[]},{**common,'params':{'dockerfile':{'source':3,'content':''}}}]:
            with self.assertRaises(KSEOError):c.create_serving_image(value,owner='test',ledger=Path('/not-created.json'),tag_ids={1})
        c.request.assert_not_called()

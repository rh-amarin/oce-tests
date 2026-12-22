#!/usr/bin/env python3
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'scripts'))
import oce_manifest as manifest


def sample():
    image = 'example.invalid/image@sha256:' + 'a' * 64
    return {'version': 1, 'source_commit': 'a' * 40, 'oce_revision': 'b' * 40,
            'controller_image': image, 'runtime_image': image, 'envoy_image': image,
            'postgres_image': image, 'sandbox_image': image, 'policy_sha256': 'c' * 64,
            'scenario_sha256': 'd' * 64, 'openshell_gateway_id': 'gw-1',
            'openshell_version': 'v1.2.3', 'openshell_build': 'build-1'}


class ManifestTests(unittest.TestCase):
    def test_identity_is_canonical_and_changes_with_any_input(self):
        value = sample()
        reverse = dict(reversed(list(value.items())))
        self.assertEqual(manifest.identity(value), manifest.identity(reverse))
        value['openshell_version'] = 'v1.2.4'
        self.assertNotEqual(manifest.identity(value), manifest.identity(reverse))

    def test_floating_images_and_missing_build_fail_closed(self):
        for field, value in (('controller_image', 'example.invalid/latest:main'),
                             ('openshell_build', ''), ('source_commit', 'main')):
            bad = sample()
            bad[field] = value
            with self.subTest(field=field), self.assertRaises(manifest.ManifestError):
                manifest.validate(bad)

    def test_extra_fields_are_rejected(self):
        value = sample()
        value['unexpected'] = 'value'
        with self.assertRaises(manifest.ManifestError):
            manifest.validate(value)


if __name__ == '__main__':
    unittest.main()

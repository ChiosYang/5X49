"""Render only: never start containers or change host networking."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

class ComposeDefaultsTests(unittest.TestCase):
    def render(self, compose_file='docker-compose.yml', **overrides):
        with tempfile.TemporaryDirectory() as temporary:
            env = {key: os.environ[key] for key in ('PATH', 'HOME', 'SYSTEMROOT') if key in os.environ}
            env.update(MEDIA_DIR=temporary, **overrides)
            output = subprocess.check_output(['docker', 'compose', '--env-file', os.devnull,
                '-f', str(ROOT / compose_file), 'config', '--format', 'json'], env=env, text=True)
            return json.loads(output)['services']

    def test_defaults_are_loopback_and_read_only(self):
        services = self.render()
        for service in services.values():
            self.assertTrue(all(port['host_ip'] == '127.0.0.1' for port in service['ports']))
        media = next(v for v in services['backend']['volumes'] if v['target'] == '/media')
        self.assertTrue(media['read_only'])
        self.assertFalse(media.get('bind', {}).get('create_host_path', False))

    def test_explicit_lan_and_write_opt_ins(self):
        services = self.render(BIND_ADDRESS='192.0.2.10', MEDIA_READ_ONLY='false')
        for service in services.values():
            self.assertTrue(all(port['host_ip'] == '192.0.2.10' for port in service['ports']))
        media = next(v for v in services['backend']['volumes'] if v['target'] == '/media')
        self.assertFalse(media.get('read_only', False))

    def test_proxy_defaults_are_empty_with_loopback_no_proxy(self):
        release_images = {
            'BACKEND_IMAGE': 'example/backend@sha256:0000000000000000000000000000000000000000000000000000000000000000',
            'FRONTEND_IMAGE': 'example/frontend@sha256:0000000000000000000000000000000000000000000000000000000000000000',
        }
        for compose_file, extra in (('docker-compose.yml', {}), ('docker-compose.release.yml', release_images)):
            services = self.render(compose_file, **extra)
            backend_env = services['backend']['environment']
            for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy'):
                self.assertIn(key, backend_env)
                self.assertEqual(backend_env[key], '')
            self.assertEqual(backend_env['NO_PROXY'], 'localhost,127.0.0.1,backend')
            self.assertEqual(backend_env['no_proxy'], 'localhost,127.0.0.1,backend')
            frontend_env = services['frontend']['environment']
            self.assertNotIn('HTTP_PROXY', frontend_env)
            self.assertNotIn('HTTPS_PROXY', frontend_env)

    def test_explicit_soft_router_proxy_opt_in_preserves_internal_no_proxy(self):
        proxy = 'http://192.0.2.2:7890'
        release_images = {
            'BACKEND_IMAGE': 'example/backend@sha256:0000000000000000000000000000000000000000000000000000000000000000',
            'FRONTEND_IMAGE': 'example/frontend@sha256:0000000000000000000000000000000000000000000000000000000000000000',
        }
        for compose_file, extra in (('docker-compose.yml', {}), ('docker-compose.release.yml', release_images)):
            services = self.render(
                compose_file,
                HTTP_PROXY=proxy,
                HTTPS_PROXY=proxy,
                NO_PROXY='.lan',
                **extra,
            )
            backend_env = services['backend']['environment']
            self.assertEqual(backend_env['HTTP_PROXY'], proxy)
            self.assertEqual(backend_env['HTTPS_PROXY'], proxy)
            self.assertEqual(backend_env['http_proxy'], proxy)
            self.assertEqual(backend_env['https_proxy'], proxy)
            self.assertEqual(backend_env['NO_PROXY'], 'localhost,127.0.0.1,backend,.lan')
            self.assertEqual(backend_env['no_proxy'], 'localhost,127.0.0.1,backend,.lan')

if __name__ == '__main__':
    unittest.main()

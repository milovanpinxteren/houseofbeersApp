"""
Deploy-time guard for Celery dispatch (loyalty/checks.py).

02-12-2026: the web image shipped without `packaging`, which kombu's redis
transport imports at module level. These tests prove the check actually
catches that shape of failure (an import that breaks, not a socket that
won't connect) and stays quiet on a healthy image.
"""
from unittest.mock import patch

from django.test import SimpleTestCase

from loyalty.checks import celery_dispatch_is_importable


class CeleryDispatchCheckTests(SimpleTestCase):

    def test_passes_when_the_transport_imports_cleanly(self):
        errors = celery_dispatch_is_importable(None)
        self.assertEqual(errors, [])

    def test_fails_when_packaging_is_missing(self):
        """Reproduces the actual 02-12-2026 failure: `packaging` absent."""
        import builtins
        real_import = builtins.__import__

        def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
            if name == 'packaging' or name.startswith('packaging.'):
                raise ModuleNotFoundError("No module named 'packaging'")
            return real_import(name, globals, locals, fromlist, level)

        with patch('builtins.__import__', side_effect=fake_import):
            errors = celery_dispatch_is_importable(None)

        self.assertEqual(len(errors), 1)
        error = errors[0]
        self.assertEqual(error.id, 'loyalty.E001')
        self.assertIn('Celery', error.msg)
        self.assertIn('packaging', error.msg)

    def test_fails_when_the_kombu_redis_transport_itself_is_unimportable(self):
        """Not just `packaging` - any break in the same import path must be
        caught, since the next broken transitive dependency will not
        necessarily be `packaging` again."""
        import builtins
        real_import = builtins.__import__

        def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
            if name == 'kombu.transport.redis' or (
                name == 'kombu.transport' and fromlist and 'redis' in fromlist
            ):
                raise ImportError('kombu redis transport is broken')
            return real_import(name, globals, locals, fromlist, level)

        with patch('builtins.__import__', side_effect=fake_import):
            errors = celery_dispatch_is_importable(None)

        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].id, 'loyalty.E001')

    def test_is_registered_with_django_checks(self):
        """Confirms it actually runs as part of `manage.py check` /
        `migrate`, not just when called directly."""
        from django.core.checks import registry

        registered = [
            fn for fn in registry.registry.registered_checks
            if getattr(fn, '__name__', '') == 'celery_dispatch_is_importable'
        ]
        self.assertEqual(len(registered), 1)

    def test_manage_py_check_reports_no_errors_on_a_healthy_environment(self):
        """End-to-end: the real `check` management command must not flag
        this on a working image (the environment these tests run in)."""
        from io import StringIO

        from django.core.management import call_command

        out = StringIO()
        try:
            call_command('check', stdout=out, stderr=out)
        except SystemExit:
            self.fail(f"manage.py check failed unexpectedly:\n{out.getvalue()}")

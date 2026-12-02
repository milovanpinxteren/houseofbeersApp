"""
Deploy-time guard: can the web process actually dispatch Celery tasks?

02-12-2026: the web image was built without `packaging`, an unpinned
transitive dependency that `kombu/transport/redis.py` imports at module
level (`from packaging.version import Version`). That import only runs the
first time something calls `.delay()` / `.apply_async()`, so every Celery
dispatch from the web process raised `ModuleNotFoundError` for four days
before anyone noticed - the worker and beat containers ran an older image
that happened to still have the package, so they looked fine.

This check makes that failure mode loud instead of silent. Django runs
registered checks as part of every management command, including the
`migrate` the Dokku postdeploy hook runs - so a broken build now fails the
deploy instead of shipping a web image that cannot queue anything.
"""
from django.core.checks import Error, register


@register()
def celery_dispatch_is_importable(app_configs, **kwargs):
    """
    Confirm the import path `.delay()` walks through resolves cleanly.

    Deliberately import-only - no socket, no Redis ping, no `.delay()`
    call. A connectivity check would flap every time Redis blips and start
    blocking deploys for reasons that have nothing to do with the image
    itself. Importing is deterministic: the same built image gives the
    same answer every time, which is exactly the property a deploy gate
    needs.
    """
    errors = []
    try:
        import packaging.version  # noqa: F401  (the dependency that went missing)
        from kombu.transport import redis as kombu_redis  # noqa: F401

        # Touch an attribute so a partially-broken module (imports fine,
        # fails on first use of something it lazily resolves) still shows up.
        kombu_redis.Transport
    except Exception as exc:
        errors.append(
            Error(
                "The web image cannot dispatch Celery tasks: importing "
                "kombu's redis transport failed. Background work (points "
                "sync, broadcasts, raffles, campaigns, scheduled tasks) "
                "will silently never run, because every .delay() / "
                ".apply_async() call raises before it reaches the broker. "
                "Likely cause: a missing or incompatible transitive "
                f"dependency (e.g. `packaging`). Underlying error: {exc!r}",
                id='loyalty.E001',
            )
        )
    return errors

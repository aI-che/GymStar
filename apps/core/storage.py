"""Static files for production (config/settings/prod.py, deploy/nginx/gymmng.conf).

Django's manifest storage gives every file a content-hashed name, so nginx can cache /static/
for days without serving stale CSS/JS. Two adjustments, both checked by
tests/test_deploy_files.py:
- `static/src/` holds the Tailwind input (README "Front-end assets"), not a served asset:
  collectstatic skips it (its `@import "tailwindcss"` would also fail post-processing).
- JS is not rewritten: vendored files are pinned by hash (tests/portal/test_layout.py) and the
  Vite build in static/dist/ already has hashed names and relative chunk imports, so only the
  JS `sourceMappingURL` rewrite is dropped (Chart.js, which needed it, was removed in U5).
  CSS url() rewriting stays."""

from django.contrib.staticfiles.apps import StaticFilesConfig as _StaticFilesConfig
from django.contrib.staticfiles.storage import ManifestStaticFilesStorage


class StaticFilesConfig(_StaticFilesConfig):
    ignore_patterns = [*_StaticFilesConfig.ignore_patterns, "src"]


class HashedStaticStorage(ManifestStaticFilesStorage):
    patterns = tuple(
        (glob, rules) for glob, rules in ManifestStaticFilesStorage.patterns if glob != "*.js"
    )

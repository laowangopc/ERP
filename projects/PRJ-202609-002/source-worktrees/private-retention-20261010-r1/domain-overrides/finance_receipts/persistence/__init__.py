"""Receipt persistence overrides with fallback to the native persistence package."""

from pkgutil import extend_path

__path__ = extend_path(__path__, __name__)

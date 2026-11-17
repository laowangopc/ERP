"""ERP legal-domain overrides layered over the native legal package."""
from pkgutil import extend_path

__path__ = extend_path(__path__, __name__)

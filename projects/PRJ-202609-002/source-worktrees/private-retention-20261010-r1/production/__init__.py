"""Production-safe model provider adapters.

The package intentionally contains no credentials and keeps the provider
disabled unless an operator explicitly enables it at runtime.
"""

from .model_gateway import (
    Evidence,
    ExtractedField,
    ExtractionOutput,
    GatewayResponse,
    ModelGateway,
    ModelGatewayError,
    ModelRequest,
    ProviderConfig,
)
from .policy import ProductionReadiness
from .usage_ledger import UsageBudget, UsageBudgetExceeded, UsageLedger, UsageLedgerError

__all__ = [
    "Evidence",
    "ExtractedField",
    "ExtractionOutput",
    "GatewayResponse",
    "ModelGateway",
    "ModelGatewayError",
    "ModelRequest",
    "ProviderConfig",
    "ProductionReadiness",
    "UsageBudget",
    "UsageBudgetExceeded",
    "UsageLedger",
    "UsageLedgerError",
]

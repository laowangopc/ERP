"""Deterministic職能智能体 orchestration primitives for the integration build.

The package deliberately does not call a cloud model.  It provides a stable
proposal/approval/execution boundary that a model adapter can use later.
"""

from .orchestrator import AgentOrchestrator, ApprovalRequired, ProposalNotFound

__all__ = ["AgentOrchestrator", "ApprovalRequired", "ProposalNotFound"]

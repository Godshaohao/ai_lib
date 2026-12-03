"""Headless QoR Review Advisor runtime, read-only tool gateway, hot-pluggable playbooks,
shared session persistence, authoritative review notes, and CAS-protected proposal engine.

Architectural invariants (enforced by AST DAG guard):
- Layer rank 6 (`application(4) -> reporting(5) -> agent(6) -> workbench(7)`).
- Strictly ZERO `flask` or `workbench` imports inside `src/ai_lib_qor/agent/`.
- L1 read-only tools never scan RAW/Formal roots and enforce 16 KB response truncation + `evidence_refs`.
- L2 mutations are strictly two-phase (`preview -> explicit human confirm/apply`) with CAS fingerprints,
  and NEVER touch `src/` source code, immutable history, or `accepted_effective*`.
"""
from .config import agent_status, load_agent_config, save_agent_config
from .playbooks import list_playbooks, load_playbook
from .proposals import ProposalConflictError, apply_proposal, preview_proposal
from .review_notes import ALLOWED_VERDICT_TAGS, VERDICT_TAG_LABELS, list_review_notes, save_review_note
from .sessions import append_session_turn, delete_session, list_sessions, load_session, session_retention_limit
from .tools import TOOL_SCHEMAS, build_offline_context_pack, run_l1_tool

__all__ = [
    'agent_status',
    'load_agent_config',
    'save_agent_config',
    'list_playbooks',
    'load_playbook',
    'ProposalConflictError',
    'preview_proposal',
    'apply_proposal',
    'ALLOWED_VERDICT_TAGS',
    'VERDICT_TAG_LABELS',
    'list_review_notes',
    'save_review_note',
    'append_session_turn',
    'delete_session',
    'list_sessions',
    'load_session',
    'session_retention_limit',
    'TOOL_SCHEMAS',
    'run_l1_tool',
    'build_offline_context_pack',
]

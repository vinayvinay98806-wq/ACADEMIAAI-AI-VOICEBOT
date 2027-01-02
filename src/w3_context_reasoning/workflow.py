"""
Schema-Validated WorkflowProposal Handoff and Approval Gate (Week 3: D19-D20).

Design principles:
- Reasoning and workflow execution are strictly separated.
- W3 NEVER executes proposed actions automatically.
- Every WorkflowProposal is validated against canonical contracts and original
  request/result grounding before handoff.
- Every proposal starts in 'pending_approval' with requires_approval=True.
- No parallel workflow engine is created; this module defines the testable
  handoff boundary adapter and a deterministic mock approval gate.
"""

from __future__ import annotations

import copy
import re
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional

from .clock import get_current_timestamp, is_time_frozen
from .schemas import ReasoningRequest, ReasoningResult, WorkflowProposal
from .validation import (
    InvalidProposalError,
    validate_request,
    validate_result,
    validate_workflow_proposal,
)

# Documented validation limits for workflow handoff identifiers and free-text fields.
MAX_ID_LENGTH = 128
MAX_APPROVER_ID_LENGTH = 128
MAX_NOTES_LENGTH = 1000
MAX_REASON_LENGTH = 1000
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")


def _validate_identifier(value: Any, field_name: str, max_len: int, exc_cls: type[Exception]) -> str:
    if not isinstance(value, str) or not value.strip():
        raise exc_cls(f"{field_name} must be a non-empty string.")
    if len(value) > max_len:
        raise exc_cls(f"{field_name} exceeds maximum length of {max_len} characters.")
    if not _SAFE_ID_RE.fullmatch(value):
        raise exc_cls(
            f"{field_name} contains invalid characters; only [A-Za-z0-9._:-] starting with alphanumeric is allowed."
        )
    return value


def _validate_text_field(
    value: Any,
    field_name: str,
    max_len: int,
    required: bool,
    exc_cls: type[Exception],
) -> str:
    if not isinstance(value, str):
        raise exc_cls(f"{field_name} must be a string, got {type(value).__name__}.")
    if "\x00" in value:
        raise exc_cls(f"{field_name} must not contain null bytes.")
    if required and not value.strip():
        raise exc_cls(f"{field_name} must be a non-empty string.")
    if len(value) > max_len:
        raise exc_cls(f"{field_name} exceeds maximum length of {max_len} characters.")
    return value


class WorkflowHandoffError(Exception):
    """Raised when handing off or updating a WorkflowProposal fails."""
    pass


@dataclass
class WorkflowHandoffResult:
    """
    Outcome emitted when a WorkflowProposal is submitted to or reviewed by
    a workflow handoff boundary / approval gate.
    """
    handoff_id: str
    proposal_id: str
    accepted: bool
    status: str  # pending_approval, approved, rejected, failed
    requires_approval: bool = True
    executed: bool = False  # Always False in W3 reasoning/approval handoff boundary
    reason: str = ""
    reviewed_by: Optional[str] = None
    timestamp: str = field(default_factory=get_current_timestamp)
    audit_trail: List[str] = field(default_factory=list)

    def copy(self) -> WorkflowHandoffResult:
        """Returns a defensive copy so callers cannot mutate internal audit history."""
        return WorkflowHandoffResult(
            handoff_id=self.handoff_id,
            proposal_id=self.proposal_id,
            accepted=self.accepted,
            status=self.status,
            requires_approval=self.requires_approval,
            executed=self.executed,
            reason=self.reason,
            reviewed_by=self.reviewed_by,
            timestamp=self.timestamp,
            audit_trail=list(self.audit_trail),
        )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def build_workflow_proposal(
    request: ReasoningRequest,
    result: ReasoningResult,
    action_type: str,
    summary: str,
    rationale: str,
    parameters: Optional[Dict[str, Any]] = None,
    proposal_id: Optional[str] = None,
    timestamp: Optional[str] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> WorkflowProposal:
    """
    Constructs and strictly validates a WorkflowProposal from a grounded ReasoningResult.

    Guarantees:
    - Request and result are validated first.
    - No-evidence / non-success results cannot propose action execution.
    - requires_approval is always True; status is always 'pending_approval'.
    """
    validate_request(request)
    validate_result(result, original_request=request)

    if result.status != "success" or not result.grounded_sources:
        raise InvalidProposalError(
            "Cannot create WorkflowProposal from an ungrounded or non-success ReasoningResult "
            f"(status={result.status!r}, grounded_sources={result.grounded_sources!r})."
        )

    prop_id = proposal_id if proposal_id is not None else f"PROP-{result.result_id.replace('RES-', '')}"
    _validate_identifier(prop_id, "proposal_id", MAX_ID_LENGTH, InvalidProposalError)
    created_at = (
        timestamp
        if timestamp is not None
        else (get_current_timestamp() if is_time_frozen() else result.created_at)
    )

    proposal = WorkflowProposal(
        proposal_id=prop_id,
        request_id=request.request_id,
        result_id=result.result_id,
        session_id=request.session_id,
        action_type=action_type,
        summary=summary,
        rationale=rationale,
        grounded_sources=list(result.grounded_sources),
        parameters=copy.deepcopy(parameters if parameters is not None else {}),
        requires_approval=True,
        status="pending_approval",
        confidence_score=result.confidence_score,
        created_at=created_at,
        metadata=copy.deepcopy(metadata if metadata is not None else {}),
    )

    validate_workflow_proposal(proposal, original_request=request, original_result=result)
    return proposal


class WorkflowHandoffAdapter(ABC):
    """
    Abstract integration boundary for routing validated WorkflowProposals to
    an external workflow module and approval gate.
    """

    @abstractmethod
    def submit_proposal(
        self,
        proposal: WorkflowProposal,
        original_request: Optional[ReasoningRequest] = None,
        original_result: Optional[ReasoningResult] = None,
    ) -> WorkflowHandoffResult:
        """Validates and queues a proposal for human/system approval without executing it."""
        pass

    @abstractmethod
    def approve_proposal(
        self,
        proposal_id: str,
        approver_id: str,
        notes: str = "",
    ) -> WorkflowHandoffResult:
        """Records explicit approval on a pending proposal (still does not auto-execute)."""
        pass

    @abstractmethod
    def reject_proposal(
        self,
        proposal_id: str,
        approver_id: str,
        reason: str,
    ) -> WorkflowHandoffResult:
        """Records explicit rejection on a pending proposal."""
        pass


class MockWorkflowHandoffAdapter(WorkflowHandoffAdapter):
    """
    Thread-safe deterministic mock workflow handoff boundary and approval gate.

    Strictly enforces:
    - Schema, identifier, length, and grounding validation before accepting any proposal.
    - Mandatory approval gate (requires_approval=True).
    - Mutual exclusion between concurrent approve/reject transitions.
    - Defensive isolation of stored and returned proposals and audit history.
    - Zero automatic execution (executed is always False).
    - Clean simulated failure path for resilience testing.
    """

    def __init__(self, force_failure: bool = False):
        if not isinstance(force_failure, bool):
            raise ValueError(f"force_failure must be a bool, got {type(force_failure).__name__}.")
        self._lock = threading.RLock()
        self.force_failure = force_failure
        self._proposals: Dict[str, WorkflowProposal] = {}
        self._history: List[WorkflowHandoffResult] = []
        self._counter: int = 0

    @property
    def proposals(self) -> Dict[str, WorkflowProposal]:
        with self._lock:
            return {k: WorkflowProposal.from_dict(v.to_dict()) for k, v in self._proposals.items()}

    @property
    def history(self) -> List[WorkflowHandoffResult]:
        with self._lock:
            return [entry.copy() for entry in self._history]

    def _next_handoff_id(self) -> str:
        self._counter += 1
        return f"HND-{self._counter:04d}"

    def submit_proposal(
        self,
        proposal: WorkflowProposal,
        original_request: Optional[ReasoningRequest] = None,
        original_result: Optional[ReasoningResult] = None,
    ) -> WorkflowHandoffResult:
        # 1. Validate schema, identifier format/length, and grounding before handoff
        validate_workflow_proposal(
            proposal,
            original_request=original_request,
            original_result=original_result,
        )
        _validate_identifier(proposal.proposal_id, "proposal_id", MAX_ID_LENGTH, InvalidProposalError)
        if proposal.status != "pending_approval":
            raise InvalidProposalError(
                f"Submitted proposal must have status 'pending_approval', got {proposal.status!r}."
            )

        stored = WorkflowProposal.from_dict(proposal.to_dict())
        ts = get_current_timestamp()

        with self._lock:
            handoff_id = self._next_handoff_id()

            # 2. Simulated downstream workflow failure path
            if self.force_failure:
                failed = WorkflowHandoffResult(
                    handoff_id=handoff_id,
                    proposal_id=stored.proposal_id,
                    accepted=False,
                    status="failed",
                    requires_approval=True,
                    executed=False,
                    reason="Simulated workflow module handoff failure.",
                    timestamp=ts,
                    audit_trail=[
                        f"Validated proposal '{stored.proposal_id}'.",
                        "Downstream workflow boundary rejected submission (simulated failure).",
                    ],
                )
                self._history.append(failed)
                return failed.copy()

            if stored.proposal_id in self._proposals:
                raise WorkflowHandoffError(
                    f"Duplicate proposal_id '{stored.proposal_id}' has already been submitted."
                )

            # 3. Store defensive copy awaiting approval; never execute automatically
            self._proposals[stored.proposal_id] = stored

            result = WorkflowHandoffResult(
                handoff_id=handoff_id,
                proposal_id=stored.proposal_id,
                accepted=True,
                status="pending_approval",
                requires_approval=True,
                executed=False,
                reason="Proposal accepted and held at approval gate; automatic execution disabled.",
                timestamp=ts,
                audit_trail=[
                    f"Validated proposal '{stored.proposal_id}' (action={stored.action_type}).",
                    f"Verified {len(stored.grounded_sources)} supporting source(s): {stored.grounded_sources}.",
                    "Queued in approval gate with status='pending_approval' and executed=False.",
                ],
            )
            self._history.append(result)
            return result.copy()

    def approve_proposal(
        self,
        proposal_id: str,
        approver_id: str,
        notes: str = "",
    ) -> WorkflowHandoffResult:
        _validate_identifier(proposal_id, "proposal_id", MAX_ID_LENGTH, WorkflowHandoffError)
        _validate_identifier(approver_id, "approver_id", MAX_APPROVER_ID_LENGTH, WorkflowHandoffError)
        _validate_text_field(notes, "notes", MAX_NOTES_LENGTH, required=False, exc_cls=WorkflowHandoffError)

        with self._lock:
            if proposal_id not in self._proposals:
                raise WorkflowHandoffError(f"Unknown proposal_id '{proposal_id}'.")

            proposal = self._proposals[proposal_id]
            if proposal.status != "pending_approval":
                raise WorkflowHandoffError(
                    f"Cannot approve proposal '{proposal_id}' from status '{proposal.status}'."
                )

            proposal.status = "approved"
            if notes:
                proposal.metadata["approval_notes"] = notes
            proposal.metadata["approved_by"] = approver_id

            result = WorkflowHandoffResult(
                handoff_id=self._next_handoff_id(),
                proposal_id=proposal_id,
                accepted=True,
                status="approved",
                requires_approval=True,
                executed=False,  # Execution remains strictly outside W3
                reason=f"Proposal approved by '{approver_id}'. Ready for separate workflow executor.",
                reviewed_by=approver_id,
                timestamp=get_current_timestamp(),
                audit_trail=[
                    f"Proposal '{proposal_id}' transitioned pending_approval -> approved by '{approver_id}'.",
                    "No automatic execution performed by W3.",
                ],
            )
            self._history.append(result)
            return result.copy()

    def reject_proposal(
        self,
        proposal_id: str,
        approver_id: str,
        reason: str,
    ) -> WorkflowHandoffResult:
        _validate_identifier(proposal_id, "proposal_id", MAX_ID_LENGTH, WorkflowHandoffError)
        _validate_identifier(approver_id, "approver_id", MAX_APPROVER_ID_LENGTH, WorkflowHandoffError)
        _validate_text_field(reason, "reason", MAX_REASON_LENGTH, required=True, exc_cls=WorkflowHandoffError)

        with self._lock:
            if proposal_id not in self._proposals:
                raise WorkflowHandoffError(f"Unknown proposal_id '{proposal_id}'.")

            proposal = self._proposals[proposal_id]
            if proposal.status != "pending_approval":
                raise WorkflowHandoffError(
                    f"Cannot reject proposal '{proposal_id}' from status '{proposal.status}'."
                )

            proposal.status = "rejected"
            proposal.metadata["rejection_reason"] = reason
            proposal.metadata["rejected_by"] = approver_id

            result = WorkflowHandoffResult(
                handoff_id=self._next_handoff_id(),
                proposal_id=proposal_id,
                accepted=False,
                status="rejected",
                requires_approval=True,
                executed=False,
                reason=reason,
                reviewed_by=approver_id,
                timestamp=get_current_timestamp(),
                audit_trail=[
                    f"Proposal '{proposal_id}' transitioned pending_approval -> rejected by '{approver_id}'.",
                    f"Rejection reason: {reason}",
                ],
            )
            self._history.append(result)
            return result.copy()

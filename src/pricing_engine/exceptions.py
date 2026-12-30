"""Domain-specific exception hierarchy for the EdTech pricing engine."""

from __future__ import annotations


class PricingEngineError(Exception):
    """Base exception for all pricing engine errors."""


class InvalidMoneyError(PricingEngineError):
    """Raised when a monetary or decimal input is invalid (e.g., raw float)."""


class ConfigValidationError(PricingEngineError):
    """Raised when a JSON/YAML pricing configuration fails validation."""


class CartValidationError(PricingEngineError):
    """Raised when a cart or line item contains invalid input data."""


class CouponError(PricingEngineError):
    """Raised in strict coupon validation mode when a coupon cannot be applied."""


class RetentionPolicyError(PricingEngineError):
    """Raised when an operation violates the 7-year soft-delete retention policy."""


class RecordNotFoundError(RetentionPolicyError):
    """Raised when a requested persisted record does not exist."""


class RecordAlreadyDeletedError(RetentionPolicyError):
    """Raised when trying to soft-delete a record that is already soft-deleted."""


class RecordNotDeletedError(RetentionPolicyError):
    """Raised when trying to restore a record that is not currently soft-deleted."""


class AuditIntegrityError(RetentionPolicyError):
    """Raised when the SHA-256 hash chain of audit events fails verification."""

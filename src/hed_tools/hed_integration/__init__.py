"""HED Integration Package.

This package provides high-level integration tools for HED (Hierarchical Event
Descriptor) validation, schema management, and tabular data processing.

Key components:
- HEDWrapper: Main interface for HED operations
- HEDValidator: Validation services for HED strings and files
- SchemaHandler: HED schema loading and management
- TabularSummaryWrapper: Tabular data analysis and sidecar generation

The package is designed to provide a clean, async-friendly interface to the
underlying HED tools while maintaining compatibility with BIDS data structures.

Usage:
    >>> from hed_tools.hed_integration import HEDWrapper
    >>> wrapper = HEDWrapper()
    >>> await wrapper.initialize()

    >>> from hed_tools.hed_integration import HEDValidator
    >>> validator = HEDValidator()

    >>> from hed_tools.hed_integration import SidecarGenerator
    >>> generator = SidecarGenerator()

    The package also provides factory functions for easy instantiation:
    >>> wrapper = create_hed_wrapper(schema_version="8.3.0")
    >>> validator = create_hed_validator()
    >>> generator = create_sidecar_generator()
"""

__version__ = "0.1.0"

# Core imports used by server.py
from .hed_wrapper import HEDWrapper
from .validation import HEDValidator
from .schema import SchemaHandler, SchemaManagerFacade

# Minimal exports - only what's actually used
__all__ = [
    "HEDWrapper",
    "HEDValidator",
    "SchemaHandler",
    "SchemaManagerFacade",
]

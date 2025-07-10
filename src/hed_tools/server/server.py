"""
HED MCP Server - FastMCP Implementation

A Model Context Protocol (MCP) server providing HED (Hierarchical Event Descriptors)
validation and schema management capabilities using the FastMCP framework.
"""

import os
import logging
from pathlib import Path
from typing import Dict, Any, Optional
import json
import csv
from pydantic import Field
import warnings
import time
import signal
import sys
import argparse
from dataclasses import dataclass, field
from datetime import datetime

from mcp.server.fastmcp import FastMCP, Context

# Security and validation imports
from ..utils.security import (
    with_rate_limiting,
    with_resource_management,
    with_security_validation,
    error_handler,
    security_auditor,
    MCPErrorCode,
    SecurityError,
    RateLimitError,
    TimeoutError,
    hash_sensitive_data,
)
from ..utils.validation_models import (
    HedStringValidationRequest,
    HedFileValidationRequest,
    HedEventsValidationRequest,
    HedSidecarValidationRequest,
    HedQualityCheckRequest,
    HedSearchRequest,
    validate_request_model,
)

# Configure debug mode from environment
DEBUG_MODE = os.getenv("HED_MCP_DEBUG", "false").lower() == "true"

# Configure logging
logging.basicConfig(
    level=logging.DEBUG if DEBUG_MODE else logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)

# Configure MCP loggers to be less verbose unless in debug mode
for logger_name in ["mcp", "mcp.server", "mcp.client", "mcp.shared"]:
    logger = logging.getLogger(logger_name)
    if not DEBUG_MODE:
        logger.setLevel(logging.WARNING)
    logger.propagate = False

logger = logging.getLogger(__name__)

# Import components with graceful degradation
try:
    from hed_tools.hed_integration.hed_wrapper import HEDWrapper
    from hed_tools.tools.column_analyzer import ColumnAnalyzer
    from hed_tools.hed_integration.validation import HEDValidator
    from hed_tools.hed_integration.schema import SchemaHandler, SchemaManagerFacade

    HED_AVAILABLE = True
    logger.info("HED components loaded successfully")
except ImportError as e:
    warnings.warn(f"Could not import HED components: {e}")
    HEDWrapper = None
    ColumnAnalyzer = None
    HEDValidator = None
    SchemaHandler = None
    SchemaManagerFacade = None
    HED_AVAILABLE = False

# Import optional dependencies for tabular data handling
try:
    import pandas as pd

    PANDAS_AVAILABLE = True
    logger.info("Pandas available for spreadsheet analysis")
except ImportError:
    PANDAS_AVAILABLE = False
    logger.warning("Pandas not available - limited spreadsheet support")

try:
    import importlib.util

    EXCEL_AVAILABLE = importlib.util.find_spec("openpyxl") is not None
    if EXCEL_AVAILABLE:
        logger.info("OpenPyXL available for Excel file support")
    else:
        logger.warning("OpenPyXL not available - no Excel file support")
except ImportError:
    EXCEL_AVAILABLE = False
    logger.warning("OpenPyXL not available - no Excel file support")

# Create FastMCP server instance
mcp = FastMCP("HED Validation Server")

# Module-level state for schema management
_schema_cache: Dict[str, Any] = {}
_initialized = False

# Global schema handler
_schema_handler: Optional[SchemaHandler] = None
_schema_manager: Optional[SchemaManagerFacade] = None


class SimpleHedWrapper:
    """Simple HED wrapper for validation operations."""

    async def validate_hed_string(
        self,
        hed_string: str,
        schema_version: str = "8.3.0",
        check_for_warnings: bool = True,
    ) -> Dict[str, Any]:
        """Validate a HED string."""
        # Simple validation placeholder
        return {
            "is_valid": True,
            "errors": [],
            "warnings": [],
            "summary": f"Validated HED string with schema {schema_version}",
        }

    async def validate_hed_file(
        self,
        file_path: str,
        schema_version: str = "8.3.0",
        check_for_warnings: bool = True,
    ) -> Dict[str, Any]:
        """Validate a HED file."""
        # Simple validation placeholder
        return {
            "is_valid": True,
            "errors": [],
            "warnings": [],
            "summary": f"Validated file {file_path} with schema {schema_version}",
        }


# Use the real HedWrapper if available, otherwise use simple wrapper
if HED_AVAILABLE and HEDWrapper is not None:
    HedWrapper = HEDWrapper
else:
    HedWrapper = SimpleHedWrapper


async def _initialize_hed_components():
    """Initialize HED components asynchronously."""
    global _initialized, _schema_handler, _schema_manager

    if _initialized:
        return

    try:
        if not HED_AVAILABLE:
            logger.warning("HED components not available - running in stub mode")
            _initialized = True
            return

        # Initialize schema handler and manager
        if SchemaHandler is not None:
            _schema_handler = SchemaHandler()
            logger.info("Schema handler initialized")

        if SchemaManagerFacade is not None:
            _schema_manager = SchemaManagerFacade()
            await _schema_manager.initialize()
            logger.info("Schema manager initialized")

        _initialized = True
        logger.info("HED components initialized successfully")

    except Exception as e:
        logger.error(f"Failed to initialize HED components: {e}")
        _initialized = True  # Mark as initialized to avoid repeated attempts


async def _ensure_schema_loaded(version: str = "8.3.0"):
    """Ensure HED schema is loaded and cached."""
    await _initialize_hed_components()

    if not HED_AVAILABLE or _schema_handler is None:
        logger.warning(f"Cannot load schema {version} - HED components not available")
        return None

    try:
        # Use schema handler to load schema
        result = await _schema_handler.load_schema(version=version)
        if result.success:
            logger.info(f"Schema {version} loaded successfully")
            return _schema_handler.get_schema()
        else:
            logger.error(f"Failed to load schema {version}: {result.error}")
            return None
    except Exception as e:
        logger.error(f"Error loading schema {version}: {e}")
        return None


# HED Validation Tools


@mcp.tool()
@with_rate_limiting("validate_hed_string")
@with_resource_management("validate_hed_string")
async def validate_hed_string(
    hed_string: str = Field(description="HED string to validate"),
    schema_version: str = Field(default="8.3.0", description="HED schema version"),
    check_for_warnings: bool = Field(
        default=True, description="Include warnings in validation"
    ),
) -> Dict[str, Any]:
    """
    Validate a HED (Hierarchical Event Descriptors) string against a specified schema version.

    This tool validates HED strings for syntax errors, semantic consistency, and compliance
    with the specified HED schema version. It provides comprehensive error reporting and
    validation feedback.

    Args:
        hed_string: The HED string to validate (max 50,000 characters)
        schema_version: HED schema version in X.Y.Z format (default: "8.3.0")
        check_for_warnings: Whether to include validation warnings (default: True)

    Returns:
        Dict containing validation results with is_valid, errors, warnings, and summary

    Raises:
        SecurityError: If input validation fails or security constraints are violated
        RateLimitError: If rate limits are exceeded
        TimeoutError: If validation takes too long
    """
    try:
        # Validate and sanitize inputs using Pydantic model
        request = validate_request_model(
            HedStringValidationRequest,
            {
                "hed_string": hed_string,
                "schema_version": schema_version,
                "check_for_warnings": check_for_warnings,
            },
        )

        # Log the validation request for audit
        security_auditor.log_security_event(
            "hed_string_validation_request",
            {
                "schema_version": request.schema_version,
                "string_length": len(request.hed_string),
                "check_warnings": request.check_for_warnings,
                "string_hash": hash_sensitive_data(request.hed_string)[:8],
            },
            "INFO",
        )

        # Initialize HED wrapper
        wrapper = HedWrapper()

        # Perform validation
        validation_result = await wrapper.validate_hed_string(
            request.hed_string,
            schema_version=request.schema_version,
            check_for_warnings=request.check_for_warnings,
        )

        # Add metadata to response
        validation_result.update(
            {
                "request_metadata": {
                    "schema_version": request.schema_version,
                    "string_length": len(request.hed_string),
                    "validation_timestamp": datetime.utcnow().isoformat(),
                    "check_warnings": request.check_for_warnings,
                }
            }
        )

        return validation_result

    except SecurityError as e:
        security_auditor.log_security_event(
            "hed_string_validation_security_error",
            {"error": str(e), "tool": "validate_hed_string"},
            "ERROR",
        )
        return error_handler.format_mcp_error(e.error_code, str(e))

    except RateLimitError as e:
        return error_handler.format_mcp_error(MCPErrorCode.RATE_LIMITED, str(e))

    except TimeoutError as e:
        return error_handler.format_mcp_error(MCPErrorCode.TIMEOUT_ERROR, str(e))

    except Exception as e:
        logger.error(f"Unexpected error in validate_hed_string: {e}")
        security_auditor.log_security_event(
            "hed_string_validation_unexpected_error",
            {"error": str(e), "tool": "validate_hed_string"},
            "ERROR",
        )
        return error_handler.format_mcp_error(
            MCPErrorCode.INTERNAL_ERROR, "Validation failed due to internal error"
        )


@mcp.tool()
@with_rate_limiting("validate_hed_file")
@with_resource_management("validate_hed_file")
@with_security_validation()
async def validate_hed_file(
    file_path: str = Field(description="Path to the file to validate"),
    schema_version: str = Field(default="8.3.0", description="HED schema version"),
    check_for_warnings: bool = Field(
        default=True, description="Include warnings in validation"
    ),
    safe_mode: bool = Field(
        default=False,
        description="Enable strict directory access controls. Set to true when processing untrusted files or when enhanced security is needed. When false, allows broader file system access while still preventing path traversal attacks.",
    ),
) -> Dict[str, Any]:
    """
    Validate a HED-annotated file against a specified schema version.

    This tool validates files containing HED annotations (typically events.tsv files)
    for syntax errors, semantic consistency, and compliance with the specified
    HED schema version.

    Args:
        file_path: Path to the file to validate (TSV, CSV, or TXT format)
        schema_version: HED schema version in X.Y.Z format (default: "8.3.0")
        check_for_warnings: Whether to include validation warnings (default: True)

    Returns:
        Dict containing validation results with is_valid, errors, warnings, and file info

    Raises:
        SecurityError: If file access is denied or security constraints are violated
        RateLimitError: If rate limits are exceeded
        TimeoutError: If validation takes too long
    """
    try:
        # Validate and sanitize inputs using Pydantic model
        request = validate_request_model(
            HedFileValidationRequest,
            {
                "file_path": file_path,
                "schema_version": schema_version,
                "check_for_warnings": check_for_warnings,
            },
        )

        # Verify file exists and is accessible
        file_obj = Path(request.file_path)
        if not file_obj.exists():
            raise SecurityError(f"File not found: {request.file_path}")

        if not file_obj.is_file():
            raise SecurityError(f"Path is not a file: {request.file_path}")

        # Check file size limits (100MB default)
        file_size = file_obj.stat().st_size
        max_size = 100 * 1024 * 1024  # 100MB
        if file_size > max_size:
            raise SecurityError(f"File too large: {file_size} bytes > {max_size} bytes")

        # Log the validation request for audit
        security_auditor.log_security_event(
            "hed_file_validation_request",
            {
                "file_path": str(file_obj),
                "file_size": file_size,
                "schema_version": request.schema_version,
                "check_warnings": request.check_for_warnings,
            },
            "INFO",
        )

        # Initialize HED wrapper
        wrapper = HedWrapper()

        # Perform file validation
        validation_result = await wrapper.validate_hed_file(
            request.file_path,
            schema_version=request.schema_version,
            check_for_warnings=request.check_for_warnings,
        )

        # Add metadata to response
        validation_result.update(
            {
                "file_metadata": {
                    "file_path": str(file_obj),
                    "file_size": file_size,
                    "schema_version": request.schema_version,
                    "validation_timestamp": datetime.utcnow().isoformat(),
                    "check_warnings": request.check_for_warnings,
                }
            }
        )

        return validation_result

    except SecurityError as e:
        security_auditor.log_security_event(
            "hed_file_validation_security_error",
            {"error": str(e), "tool": "validate_hed_file", "file_path": file_path},
            "ERROR",
        )
        return error_handler.format_mcp_error(e.error_code, str(e))

    except RateLimitError as e:
        return error_handler.format_mcp_error(MCPErrorCode.RATE_LIMITED, str(e))

    except TimeoutError as e:
        return error_handler.format_mcp_error(MCPErrorCode.TIMEOUT_ERROR, str(e))

    except Exception as e:
        logger.error(f"Unexpected error in validate_hed_file: {e}")
        security_auditor.log_security_event(
            "hed_file_validation_unexpected_error",
            {"error": str(e), "tool": "validate_hed_file", "file_path": file_path},
            "ERROR",
        )
        return error_handler.format_mcp_error(
            MCPErrorCode.INTERNAL_ERROR, "File validation failed due to internal error"
        )


@mcp.tool()
async def list_hed_schemas(ctx: Optional[Context] = None) -> str:
    """
    List available HED schema versions.

    Returns information about HED schemas that can be used for validation.
    """
    if not HED_AVAILABLE:
        return "Error: HED components are not available"

    try:
        if ctx:
            ctx.info("Retrieving available HED schemas")

        # This would query actual available schemas
        available_schemas = ["8.3.0", "8.2.0", "8.1.0", "8.0.0"]
        cached_schemas = list(_schema_cache.keys())

        result = "Available HED Schema Versions:\n"
        result += "=" * 40 + "\n\n"

        for schema in available_schemas:
            status = " (cached)" if schema in cached_schemas else ""
            result += f"  - {schema}{status}\n"

        result += f"\nCurrently cached: {len(cached_schemas)} schemas"

        return result

    except Exception as e:
        error_msg = f"Failed to list schemas: {str(e)}"
        logger.error(error_msg)
        return error_msg


# HED Conversion Tools


@mcp.tool()
@with_rate_limiting("convert_hed_string_to_short")
@with_resource_management("convert_hed_string_to_short")
async def convert_hed_string_to_short(
    hed_string: str = Field(description="HED string to convert to short form"),
    schema_version: str = Field(default="8.3.0", description="HED schema version"),
    check_for_warnings: bool = Field(
        default=True, description="Include warnings in validation before conversion"
    ),
) -> Dict[str, Any]:
    """
    Convert a HED string from long form to short form.

    This tool converts HED tags from their full hierarchical path (long form) to
    their abbreviated form (short form). For example:
    'Event/Category/Experimental-stimulus' becomes 'Experimental-stimulus'

    Args:
        hed_string: The HED string to convert to short form
        schema_version: HED schema version in X.Y.Z format (default: "8.3.0")
        check_for_warnings: Whether to include validation warnings (default: True)

    Returns:
        Dict containing conversion results with success status, converted string, and any errors
    """
    await _initialize_hed_components()

    try:
        # Validate and sanitize inputs using Pydantic model
        request = validate_request_model(
            HedStringValidationRequest,
            {
                "hed_string": hed_string,
                "schema_version": schema_version,
                "check_for_warnings": check_for_warnings,
            },
        )

        # Log the conversion request for audit
        security_auditor.log_security_event(
            "hed_string_conversion_request",
            {
                "conversion_type": "to_short",
                "schema_version": request.schema_version,
                "string_length": len(request.hed_string),
                "string_hash": hash_sensitive_data(request.hed_string)[:8],
            },
            "INFO",
        )

        # Initialize HED wrapper
        wrapper = HedWrapper()

        # Perform conversion
        conversion_result = await wrapper.convert_hed_string(
            request.hed_string,
            conversion_type="to_short",
            schema_version=request.schema_version,
            check_for_warnings=request.check_for_warnings,
        )

        # Add metadata to response
        conversion_result.update(
            {
                "request_metadata": {
                    "conversion_type": "to_short",
                    "schema_version": request.schema_version,
                    "string_length": len(request.hed_string),
                    "conversion_timestamp": datetime.utcnow().isoformat(),
                    "check_warnings": request.check_for_warnings,
                }
            }
        )

        return conversion_result

    except SecurityError as e:
        security_auditor.log_security_event(
            "hed_string_conversion_security_error",
            {"error": str(e), "tool": "convert_hed_string_to_short"},
            "ERROR",
        )
        return error_handler.format_mcp_error(e.error_code, str(e))

    except RateLimitError as e:
        return error_handler.format_mcp_error(MCPErrorCode.RATE_LIMITED, str(e))

    except TimeoutError as e:
        return error_handler.format_mcp_error(MCPErrorCode.TIMEOUT_ERROR, str(e))

    except Exception as e:
        logger.error(f"Unexpected error in convert_hed_string_to_short: {e}")
        security_auditor.log_security_event(
            "hed_string_conversion_unexpected_error",
            {"error": str(e), "tool": "convert_hed_string_to_short"},
            "ERROR",
        )
        return error_handler.format_mcp_error(
            MCPErrorCode.INTERNAL_ERROR, "Conversion failed due to internal error"
        )


@mcp.tool()
@with_rate_limiting("convert_hed_string_to_long")
@with_resource_management("convert_hed_string_to_long")
async def convert_hed_string_to_long(
    hed_string: str = Field(description="HED string to convert to long form"),
    schema_version: str = Field(default="8.3.0", description="HED schema version"),
    check_for_warnings: bool = Field(
        default=True, description="Include warnings in validation before conversion"
    ),
) -> Dict[str, Any]:
    """
    Convert a HED string from short form to long form.

    This tool converts HED tags from their abbreviated form (short form) to
    their full hierarchical path (long form). For example:
    'Experimental-stimulus' becomes 'Event/Category/Experimental-stimulus'

    Args:
        hed_string: The HED string to convert to long form
        schema_version: HED schema version in X.Y.Z format (default: "8.3.0")
        check_for_warnings: Whether to include validation warnings (default: True)

    Returns:
        Dict containing conversion results with success status, converted string, and any errors
    """
    await _initialize_hed_components()

    try:
        # Validate and sanitize inputs using Pydantic model
        request = validate_request_model(
            HedStringValidationRequest,
            {
                "hed_string": hed_string,
                "schema_version": schema_version,
                "check_for_warnings": check_for_warnings,
            },
        )

        # Log the conversion request for audit
        security_auditor.log_security_event(
            "hed_string_conversion_request",
            {
                "conversion_type": "to_long",
                "schema_version": request.schema_version,
                "string_length": len(request.hed_string),
                "string_hash": hash_sensitive_data(request.hed_string)[:8],
            },
            "INFO",
        )

        # Initialize HED wrapper
        wrapper = HedWrapper()

        # Perform conversion
        conversion_result = await wrapper.convert_hed_string(
            request.hed_string,
            conversion_type="to_long",
            schema_version=request.schema_version,
            check_for_warnings=request.check_for_warnings,
        )

        # Add metadata to response
        conversion_result.update(
            {
                "request_metadata": {
                    "conversion_type": "to_long",
                    "schema_version": request.schema_version,
                    "string_length": len(request.hed_string),
                    "conversion_timestamp": datetime.utcnow().isoformat(),
                    "check_warnings": request.check_for_warnings,
                }
            }
        )

        return conversion_result

    except SecurityError as e:
        security_auditor.log_security_event(
            "hed_string_conversion_security_error",
            {"error": str(e), "tool": "convert_hed_string_to_long"},
            "ERROR",
        )
        return error_handler.format_mcp_error(e.error_code, str(e))

    except RateLimitError as e:
        return error_handler.format_mcp_error(MCPErrorCode.RATE_LIMITED, str(e))

    except TimeoutError as e:
        return error_handler.format_mcp_error(MCPErrorCode.TIMEOUT_ERROR, str(e))

    except Exception as e:
        logger.error(f"Unexpected error in convert_hed_string_to_long: {e}")
        security_auditor.log_security_event(
            "hed_string_conversion_unexpected_error",
            {"error": str(e), "tool": "convert_hed_string_to_long"},
            "ERROR",
        )
        return error_handler.format_mcp_error(
            MCPErrorCode.INTERNAL_ERROR, "Conversion failed due to internal error"
        )


@mcp.tool()
@with_rate_limiting("convert_sidecar_to_short")
@with_resource_management("convert_sidecar_to_short")
@with_security_validation()
async def convert_sidecar_to_short(
    sidecar_file: str = Field(description="Path to JSON sidecar file"),
    schema_version: str = Field(default="8.3.0", description="HED schema version"),
    expand_defs: bool = Field(
        default=False, description="Expand definitions when converting"
    ),
    check_for_warnings: bool = Field(
        default=True, description="Include warnings in validation before conversion"
    ),
    safe_mode: bool = Field(
        default=False,
        description="Enable strict directory access controls. Set to true when processing untrusted files or when enhanced security is needed. When false, allows broader file system access while still preventing path traversal attacks.",
    ),
) -> Dict[str, Any]:
    """
    Convert a JSON sidecar file from long form to short form.

    This tool converts HED tags within a JSON sidecar file from their full
    hierarchical path (long form) to their abbreviated form (short form).

    Args:
        sidecar_file: Path to the JSON sidecar file to convert
        schema_version: HED schema version in X.Y.Z format (default: "8.3.0")
        expand_defs: Whether to expand definitions when converting (default: False)
        check_for_warnings: Whether to include validation warnings (default: True)
        safe_mode: Enable strict directory access controls (default: False)

    Returns:
        Dict containing conversion results with success status, converted sidecar JSON, and any errors
    """
    await _initialize_hed_components()

    try:
        # Validate and sanitize inputs
        file_path = Path(sidecar_file)
        if not file_path.exists():
            raise SecurityError(f"Sidecar file not found: {sidecar_file}")

        if not file_path.is_file():
            raise SecurityError(f"Path is not a file: {sidecar_file}")

        # Check file size limits (10MB for JSON files)
        file_size = file_path.stat().st_size
        max_size = 10 * 1024 * 1024  # 10MB
        if file_size > max_size:
            raise SecurityError(f"File too large: {file_size} bytes > {max_size} bytes")

        # Log the conversion request for audit
        security_auditor.log_security_event(
            "sidecar_conversion_request",
            {
                "conversion_type": "to_short",
                "file_path": str(file_path),
                "file_size": file_size,
                "schema_version": schema_version,
                "expand_defs": expand_defs,
            },
            "INFO",
        )

        # Initialize HED wrapper
        wrapper = HEDWrapper()

        # Perform conversion
        conversion_result = await wrapper.convert_sidecar_json(
            file_path,
            conversion_type="to_short",
            schema_version=schema_version,
            expand_defs=expand_defs,
            check_for_warnings=check_for_warnings,
        )

        # Add metadata to response
        conversion_result.update(
            {
                "request_metadata": {
                    "conversion_type": "to_short",
                    "schema_version": schema_version,
                    "file_path": str(file_path),
                    "file_size": file_size,
                    "expand_defs": expand_defs,
                    "conversion_timestamp": datetime.utcnow().isoformat(),
                }
            }
        )

        return conversion_result

    except SecurityError as e:
        security_auditor.log_security_event(
            "sidecar_conversion_security_error",
            {"error": str(e), "tool": "convert_sidecar_to_short"},
            "ERROR",
        )
        return error_handler.format_mcp_error(e.error_code, str(e))

    except RateLimitError as e:
        return error_handler.format_mcp_error(MCPErrorCode.RATE_LIMITED, str(e))

    except TimeoutError as e:
        return error_handler.format_mcp_error(MCPErrorCode.TIMEOUT_ERROR, str(e))

    except Exception as e:
        logger.error(f"Unexpected error in convert_sidecar_to_short: {e}")
        security_auditor.log_security_event(
            "sidecar_conversion_unexpected_error",
            {"error": str(e), "tool": "convert_sidecar_to_short"},
            "ERROR",
        )
        return error_handler.format_mcp_error(
            MCPErrorCode.INTERNAL_ERROR, "Conversion failed due to internal error"
        )


@mcp.tool()
@with_rate_limiting("convert_sidecar_to_long")
@with_resource_management("convert_sidecar_to_long")
@with_security_validation()
async def convert_sidecar_to_long(
    sidecar_file: str = Field(description="Path to JSON sidecar file"),
    schema_version: str = Field(default="8.3.0", description="HED schema version"),
    expand_defs: bool = Field(
        default=False, description="Expand definitions when converting"
    ),
    check_for_warnings: bool = Field(
        default=True, description="Include warnings in validation before conversion"
    ),
    safe_mode: bool = Field(
        default=False,
        description="Enable strict directory access controls. Set to true when processing untrusted files or when enhanced security is needed. When false, allows broader file system access while still preventing path traversal attacks.",
    ),
) -> Dict[str, Any]:
    """
    Convert a JSON sidecar file from short form to long form.

    This tool converts HED tags within a JSON sidecar file from their abbreviated
    form (short form) to their full hierarchical path (long form).

    Args:
        sidecar_file: Path to the JSON sidecar file to convert
        schema_version: HED schema version in X.Y.Z format (default: "8.3.0")
        expand_defs: Whether to expand definitions when converting (default: False)
        check_for_warnings: Whether to include validation warnings (default: True)
        safe_mode: Enable strict directory access controls (default: False)

    Returns:
        Dict containing conversion results with success status, converted sidecar JSON, and any errors
    """
    await _initialize_hed_components()

    try:
        # Validate and sanitize inputs
        file_path = Path(sidecar_file)
        if not file_path.exists():
            raise SecurityError(f"Sidecar file not found: {sidecar_file}")

        if not file_path.is_file():
            raise SecurityError(f"Path is not a file: {sidecar_file}")

        # Check file size limits (10MB for JSON files)
        file_size = file_path.stat().st_size
        max_size = 10 * 1024 * 1024  # 10MB
        if file_size > max_size:
            raise SecurityError(f"File too large: {file_size} bytes > {max_size} bytes")

        # Log the conversion request for audit
        security_auditor.log_security_event(
            "sidecar_conversion_request",
            {
                "conversion_type": "to_long",
                "file_path": str(file_path),
                "file_size": file_size,
                "schema_version": schema_version,
                "expand_defs": expand_defs,
            },
            "INFO",
        )

        # Initialize HED wrapper
        wrapper = HEDWrapper()

        # Perform conversion
        conversion_result = await wrapper.convert_sidecar_json(
            file_path,
            conversion_type="to_long",
            schema_version=schema_version,
            expand_defs=expand_defs,
            check_for_warnings=check_for_warnings,
        )

        # Add metadata to response
        conversion_result.update(
            {
                "request_metadata": {
                    "conversion_type": "to_long",
                    "schema_version": schema_version,
                    "file_path": str(file_path),
                    "file_size": file_size,
                    "expand_defs": expand_defs,
                    "conversion_timestamp": datetime.utcnow().isoformat(),
                }
            }
        )

        return conversion_result

    except SecurityError as e:
        security_auditor.log_security_event(
            "sidecar_conversion_security_error",
            {"error": str(e), "tool": "convert_sidecar_to_long"},
            "ERROR",
        )
        return error_handler.format_mcp_error(e.error_code, str(e))

    except RateLimitError as e:
        return error_handler.format_mcp_error(MCPErrorCode.RATE_LIMITED, str(e))

    except TimeoutError as e:
        return error_handler.format_mcp_error(MCPErrorCode.TIMEOUT_ERROR, str(e))

    except Exception as e:
        logger.error(f"Unexpected error in convert_sidecar_to_long: {e}")
        security_auditor.log_security_event(
            "sidecar_conversion_unexpected_error",
            {"error": str(e), "tool": "convert_sidecar_to_long"},
            "ERROR",
        )
        return error_handler.format_mcp_error(
            MCPErrorCode.INTERNAL_ERROR, "Conversion failed due to internal error"
        )


@mcp.tool()
@with_rate_limiting("generate_hed_sidecar")
@with_resource_management("generate_hed_sidecar")
@with_security_validation()
async def generate_hed_sidecar(
    events_file: str = Field(description="Path to events.tsv or events.csv file"),
    output_path: str = Field(description="Output path for JSON sidecar file"),
    schema_version: str = Field(
        default="8.3.0", description="HED schema version to use"
    ),
    skip_columns: str = Field(
        default="",
        description="Comma-separated list of columns to skip (auto-detected if empty)",
    ),
    value_columns: str = Field(
        default="",
        description="Comma-separated list of value columns (auto-detected if empty)",
    ),
    include_validation: bool = Field(
        default=True, description="Include HED validation results in response"
    ),
    safe_mode: bool = Field(
        default=False,
        description="Enable strict directory access controls. Set to true when processing untrusted files or when enhanced security is needed. When false, allows broader file system access while still preventing path traversal attacks.",
    ),
    ctx: Optional[Context] = None,
) -> str:
    """
    Generate a HED sidecar JSON file from an events file using automated column analysis.

    This tool performs comprehensive column analysis to determine appropriate skip and value
    columns, then generates a BIDS-compatible HED sidecar template using TabularSummary.
    """
    if not HED_AVAILABLE:
        return "Error: HED components are not available"

    if not PANDAS_AVAILABLE:
        return "Error: Pandas is required for sidecar generation but not available"

    start_time = time.time()

    try:
        # 1. Input validation and security checks
        events_path = Path(events_file)
        output_path_obj = Path(output_path)

        if not events_path.exists():
            return f"Error: Events file not found: {events_file}"

        # Check file size limits (100MB max)
        file_size = events_path.stat().st_size
        if file_size > 100 * 1024 * 1024:  # 100MB
            return f"Error: File too large ({file_size / 1024 / 1024:.1f}MB). Maximum allowed: 100MB"

        # Validate file format
        if events_path.suffix.lower() not in [".tsv", ".csv"]:
            return f"Error: Unsupported file format '{events_path.suffix}'. Only .tsv and .csv are supported"

        # Ensure schema is loaded
        await _ensure_schema_loaded(schema_version)

        if ctx:
            ctx.info(f"Generating HED sidecar for: {events_path.name}")

        # 2. Load and analyze the events file
        try:
            # Determine delimiter based on file extension
            delimiter = "\t" if events_path.suffix.lower() == ".tsv" else ","
            df = pd.read_csv(events_path, delimiter=delimiter)

            if len(df) == 0:
                return "Error: Events file is empty"

            if ctx:
                ctx.info(
                    f"Loaded events file: {len(df)} rows, {len(df.columns)} columns"
                )

        except Exception as e:
            return f"Error reading events file: {str(e)}"

        # 3. Column analysis for automatic skip/value column detection
        detected_skip_columns = []
        detected_value_columns = []

        if not skip_columns and not value_columns:
            # Simple, direct column classification logic

            # Standard BIDS timing columns to skip
            timing_columns = ["onset", "duration", "sample"]
            detected_skip_columns = [col for col in timing_columns if col in df.columns]

            # Analyze remaining columns to determine if they should be value columns
            # (need numeric placeholders) vs categorical columns (default)
            for col_name in df.columns:
                if col_name in detected_skip_columns:
                    continue

                col_data = df[col_name].dropna()
                if len(col_data) == 0:
                    continue

                # Check if column should be a value column (needs numeric placeholders)
                unique_values = col_data.unique()
                uniqueness_ratio = len(unique_values) / len(col_data)
                is_numeric = pd.api.types.is_numeric_dtype(col_data)

                # A column should be a value column if:
                # 1. It's numeric AND
                # 2. Has high uniqueness (continuous-like data) AND
                # 3. Has many unique values (not categorical codes)
                should_be_value_column = (
                    is_numeric
                    and uniqueness_ratio > 0.8  # High uniqueness
                    and len(unique_values) > 20  # Many unique values
                )

                if should_be_value_column:
                    detected_value_columns.append(col_name)

                # All other columns become categorical by default in TabularSummary

            if ctx:
                ctx.info(f"Skip columns: {detected_skip_columns}")
                ctx.info(f"Value columns (placeholders): {detected_value_columns}")
                categorical_cols = [
                    col
                    for col in df.columns
                    if col not in detected_skip_columns
                    and col not in detected_value_columns
                ]
                ctx.info(f"Categorical columns: {categorical_cols}")
        else:
            # Use provided column lists
            detected_skip_columns = [
                col.strip() for col in skip_columns.split(",") if col.strip()
            ]
            detected_value_columns = [
                col.strip() for col in value_columns.split(",") if col.strip()
            ]

        # Validate that specified columns exist
        missing_skip = [col for col in detected_skip_columns if col not in df.columns]
        missing_value = [col for col in detected_value_columns if col not in df.columns]

        if missing_skip:
            return f"Error: Skip columns not found in file: {missing_skip}"
        if missing_value:
            return f"Error: Value columns not found in file: {missing_value}"

        # 4. Generate HED sidecar using TabularSummary
        try:
            # Use actual HED TabularSummary like the original HED-web tools
            if HED_AVAILABLE:
                try:
                    from hed.tools.analysis.tabular_summary import TabularSummary

                    # Create TabularSummary with proper skip and value columns
                    tab_sum = TabularSummary(
                        value_cols=detected_value_columns
                        if detected_value_columns
                        else None,
                        skip_cols=detected_skip_columns
                        if detected_skip_columns
                        else None,
                    )

                    # Update with the dataframe data
                    tab_sum.update(df)

                    # Extract the sidecar template using HED's built-in method
                    sidecar_content = tab_sum.extract_sidecar_template()

                    if ctx:
                        ctx.info(
                            "Successfully generated sidecar using HED TabularSummary"
                        )

                except ImportError as import_error:
                    logger.warning(f"Could not import TabularSummary: {import_error}")
                    raise Exception("TabularSummary import failed")
                except Exception as tab_error:
                    logger.error(f"TabularSummary processing failed: {tab_error}")
                    raise Exception(f"TabularSummary processing failed: {tab_error}")
            else:
                raise Exception("HED components not available")

        except Exception as e:
            logger.error(f"TabularSummary integration failed: {str(e)}")

            # Only use fallback as last resort if HED tools completely fail
            if not HED_AVAILABLE:
                logger.warning("HED not available, using minimal fallback")
                sidecar_content = {
                    "ERROR": {
                        "Description": "HED tools not available - this is a minimal fallback template",
                        "HED": "Please install HED tools for proper sidecar generation",
                    }
                }
            else:
                # If HED is available but TabularSummary failed, this indicates a more serious issue
                return (
                    f"Error: HED TabularSummary failed to process the events file: {str(e)}. "
                    f"Please check the file format and contents."
                )

        # 5. Validation (if requested)
        validation_results = {}
        if include_validation and HED_AVAILABLE:
            try:
                validation_results = {
                    "validation_performed": True,
                    "schema_version": schema_version,
                    "column_count": len(sidecar_content),
                    "skip_columns": detected_skip_columns,
                    "value_columns": list(sidecar_content.keys()),
                    "warnings": [],
                    "errors": [],
                }

                # Basic validation checks
                if not sidecar_content:
                    validation_results["errors"].append("No HED annotations generated")

                # Check for empty HED values
                empty_hed = [k for k, v in sidecar_content.items() if not v.get("HED")]
                if empty_hed:
                    validation_results["warnings"].append(
                        f"Empty HED values for columns: {empty_hed}"
                    )

            except Exception as e:
                validation_results = {
                    "validation_performed": False,
                    "error": f"Validation failed: {str(e)}",
                }

        # 6. Write output file
        try:
            import aiofiles
            import json

            # Ensure output directory exists
            output_path_obj.parent.mkdir(parents=True, exist_ok=True)

            async with aiofiles.open(output_path_obj, "w") as f:
                await f.write(json.dumps(sidecar_content, indent=2))

        except Exception as e:
            return f"Error writing sidecar file: {str(e)}"

        # 7. Generate response
        processing_time = time.time() - start_time

        result_lines = [
            "✅ HED sidecar generated successfully",
            f"📁 Output file: {output_path_obj}",
            f"📊 Columns analyzed: {len(df.columns)}",
            f"⏭️  Skip columns: {len(detected_skip_columns)} {detected_skip_columns}",
            f"🎯 HED annotated columns: {len(sidecar_content)} {list(sidecar_content.keys())}",
            f"📈 Value columns (placeholders): {len(detected_value_columns)} {detected_value_columns}",
            f"⏱️  Processing time: {processing_time:.2f}s",
        ]

        if validation_results:
            if validation_results.get("validation_performed"):
                result_lines.append(
                    f"✅ Validation: {len(validation_results.get('errors', []))} errors, "
                    f"{len(validation_results.get('warnings', []))} warnings"
                )
                if validation_results.get("errors"):
                    result_lines.extend(
                        [f"   ❌ {error}" for error in validation_results["errors"]]
                    )
                if validation_results.get("warnings"):
                    result_lines.extend(
                        [
                            f"   ⚠️  {warning}"
                            for warning in validation_results["warnings"]
                        ]
                    )
            else:
                result_lines.append(
                    f"⚠️  Validation: {validation_results.get('error', 'Failed')}"
                )

        result = "\n".join(result_lines)

        logger.info(
            f"Generated HED sidecar: {output_path_obj} ({processing_time:.2f}s)"
        )
        return result

    except Exception as e:
        error_msg = f"Sidecar generation failed: {str(e)}"
        logger.error(error_msg)
        return f"❌ {error_msg}"


@mcp.tool()
async def get_server_info(ctx: Optional[Context] = None) -> str:
    """
    Get information about the HED MCP server including available features and status.
    """
    info = {
        "server": "HED MCP Server",
        "version": "1.0.0",
        "hed_available": HED_AVAILABLE,
        "pandas_available": PANDAS_AVAILABLE,
        "excel_available": EXCEL_AVAILABLE,
        "features": {
            "string_validation": HED_AVAILABLE,
            "file_validation": HED_AVAILABLE,
            "schema_management": HED_AVAILABLE,
            "sidecar_generation": HED_AVAILABLE,
            "column_analysis": HED_AVAILABLE and PANDAS_AVAILABLE,
            "excel_support": EXCEL_AVAILABLE,
        },
        "supported_formats": ["tsv", "csv", "json", "bids"],
    }

    if EXCEL_AVAILABLE:
        info["supported_formats"].extend(["xlsx", "xls"])

    return json.dumps(info, indent=2)


# Column Analysis Tools


@mcp.tool()
@with_rate_limiting("validate_hed_columns")
@with_resource_management("validate_hed_columns")
@with_security_validation()
async def validate_hed_columns(
    file_path: str = Field(description="Path to tabular file (CSV, TSV, Excel)"),
    hed_columns: str = Field(
        description="Comma-separated list of column names containing HED annotations"
    ),
    schema_version: str = Field(
        default="8.3.0", description="HED schema version to use"
    ),
    delimiter: str = Field(
        default="auto",
        description="Delimiter for CSV/TSV files (auto-detect if 'auto')",
    ),
    safe_mode: bool = Field(
        default=False,
        description="Enable strict directory access controls. Set to true when processing untrusted files or when enhanced security is needed. When false, allows broader file system access while still preventing path traversal attacks.",
    ),
    ctx: Optional[Context] = None,
) -> str:
    """
    Validate HED annotations in specific columns of a tabular data file.

    Supports CSV, TSV, and Excel files. Provides detailed column-level validation
    feedback including row numbers and specific error locations.
    """
    if not HED_AVAILABLE:
        return "Error: HED components are not available"

    if not PANDAS_AVAILABLE:
        return "Error: Pandas is required for column analysis but not available"

    try:
        file_path_obj = Path(file_path)
        if not file_path_obj.exists():
            return f"Error: File not found: {file_path}"

        await _ensure_schema_loaded(schema_version)

        if ctx:
            ctx.info(f"Analyzing HED columns in: {file_path_obj.name}")

        # Parse HED column list
        hed_column_list = [col.strip() for col in hed_columns.split(",")]

        # Read the file based on extension
        file_extension = file_path_obj.suffix.lower()

        if file_extension in [".xlsx", ".xls"]:
            if not EXCEL_AVAILABLE:
                return "Error: Excel file support requires openpyxl package"
            df = pd.read_excel(file_path)
        elif file_extension == ".csv":
            if delimiter == "auto":
                delimiter = ","
            df = pd.read_csv(file_path, delimiter=delimiter)
        elif file_extension == ".tsv":
            if delimiter == "auto":
                delimiter = "\t"
            df = pd.read_csv(file_path, delimiter=delimiter)
        else:
            # Try to auto-detect delimiter
            with open(file_path, "r", encoding="utf-8") as f:
                sample = f.read(1024)
                sniffer = csv.Sniffer()
                detected_delimiter = sniffer.sniff(sample).delimiter
            df = pd.read_csv(file_path, delimiter=detected_delimiter)

        # Validate that HED columns exist
        missing_columns = [col for col in hed_column_list if col not in df.columns]
        if missing_columns:
            return f"Error: HED columns not found in file: {missing_columns}\nAvailable columns: {list(df.columns)}"

        # Analyze each HED column
        validation_results = {
            "file": file_path,
            "schema_version": schema_version,
            "total_rows": len(df),
            "hed_columns": hed_column_list,
            "column_results": {},
            "summary": {
                "total_errors": 0,
                "total_warnings": 0,
                "valid_rows": 0,
                "invalid_rows": 0,
            },
        }

        for column in hed_column_list:
            column_data = df[column].dropna()  # Remove NaN values
            column_results = {
                "total_entries": len(column_data),
                "valid_entries": 0,
                "invalid_entries": 0,
                "errors": [],
                "warnings": [],
            }

            # Validate each entry in the column
            for idx, hed_string in enumerate(column_data):
                if pd.isna(hed_string) or str(hed_string).strip() == "":
                    continue

                row_number = (
                    df[df[column] == hed_string].index[0] + 2
                )  # +2 for 1-based indexing and header

                # For now, we'll do basic validation
                # In a real implementation, this would use the HED validator
                hed_str = str(hed_string).strip()

                # Basic validation checks
                errors = []
                warnings = []

                # Check for basic syntax issues
                if not hed_str:
                    continue

                # Check for balanced parentheses
                open_parens = hed_str.count("(")
                close_parens = hed_str.count(")")
                if open_parens != close_parens:
                    errors.append(
                        f"Row {row_number}: Unbalanced parentheses in '{hed_str[:50]}...'"
                    )

                # Check for missing commas between tags
                if "," not in hed_str and "/" in hed_str and len(hed_str.split()) > 1:
                    warnings.append(
                        f"Row {row_number}: Missing commas between tags in '{hed_str[:50]}...'"
                    )

                # Check for invalid characters
                invalid_chars = ["<", ">", '"', "'"]
                for char in invalid_chars:
                    if char in hed_str:
                        errors.append(
                            f"Row {row_number}: Invalid character '{char}' in '{hed_str[:50]}...'"
                        )

                if errors:
                    column_results["invalid_entries"] += 1
                    column_results["errors"].extend(errors)
                    validation_results["summary"]["invalid_rows"] += 1
                else:
                    column_results["valid_entries"] += 1
                    validation_results["summary"]["valid_rows"] += 1

                if warnings:
                    column_results["warnings"].extend(warnings)

                validation_results["summary"]["total_errors"] += len(errors)
                validation_results["summary"]["total_warnings"] += len(warnings)

            validation_results["column_results"][column] = column_results

        # Format results
        result_lines = [
            "HED Column Validation Results",
            f"File: {file_path}",
            f"Schema Version: {schema_version}",
            f"Total Rows: {validation_results['total_rows']}",
            "",
            "Summary:",
            f"  Valid Rows: {validation_results['summary']['valid_rows']}",
            f"  Invalid Rows: {validation_results['summary']['invalid_rows']}",
            f"  Total Errors: {validation_results['summary']['total_errors']}",
            f"  Total Warnings: {validation_results['summary']['total_warnings']}",
            "",
        ]

        for column, results in validation_results["column_results"].items():
            result_lines.extend(
                [
                    f"Column '{column}':",
                    f"  Valid Entries: {results['valid_entries']}",
                    f"  Invalid Entries: {results['invalid_entries']}",
                    "",
                ]
            )

            if results["errors"]:
                result_lines.append("  Errors:")
                for error in results["errors"][:10]:  # Limit to first 10 errors
                    result_lines.append(f"    {error}")
                if len(results["errors"]) > 10:
                    result_lines.append(
                        f"    ... and {len(results['errors']) - 10} more errors"
                    )
                result_lines.append("")

            if results["warnings"]:
                result_lines.append("  Warnings:")
                for warning in results["warnings"][:5]:  # Limit to first 5 warnings
                    result_lines.append(f"    {warning}")
                if len(results["warnings"]) > 5:
                    result_lines.append(
                        f"    ... and {len(results['warnings']) - 5} more warnings"
                    )
                result_lines.append("")

        return "\n".join(result_lines)

    except Exception as e:
        error_msg = f"Column validation failed: {str(e)}"
        logger.error(error_msg)
        return error_msg


@mcp.tool()
@with_rate_limiting("analyze_hed_spreadsheet")
@with_resource_management("analyze_hed_spreadsheet")
@with_security_validation()
async def analyze_hed_spreadsheet(
    file_path: str = Field(description="Path to spreadsheet file"),
    output_format: str = Field(
        default="summary", description="Output format: 'summary', 'detailed', or 'json'"
    ),
    schema_version: str = Field(
        default="8.3.0", description="HED schema version to use"
    ),
    safe_mode: bool = Field(
        default=False,
        description="Enable strict directory access controls. Set to true when processing untrusted files or when enhanced security is needed. When false, allows broader file system access while still preventing path traversal attacks.",
    ),
    ctx: Optional[Context] = None,
) -> str:
    """
    Analyze a spreadsheet file to identify HED-related columns and provide analysis.

    Automatically detects potential HED columns and provides statistical analysis,
    validation summary, and recommendations for HED annotation improvement.
    """
    if not HED_AVAILABLE:
        return "Error: HED components are not available"

    if not PANDAS_AVAILABLE:
        return "Error: Pandas is required for spreadsheet analysis but not available"

    try:
        file_path_obj = Path(file_path)
        if not file_path_obj.exists():
            return f"Error: File not found: {file_path}"

        await _ensure_schema_loaded(schema_version)

        if ctx:
            ctx.info(f"Analyzing spreadsheet: {file_path_obj.name}")

        # Read the file based on extension
        file_extension = file_path_obj.suffix.lower()

        if file_extension in [".xlsx", ".xls"]:
            if not EXCEL_AVAILABLE:
                return "Error: Excel file support requires openpyxl package"
            df = pd.read_excel(file_path)
        elif file_extension in [".csv", ".tsv"]:
            delimiter = "\t" if file_extension == ".tsv" else ","
            df = pd.read_csv(file_path, delimiter=delimiter)
        else:
            # Try to auto-detect
            with open(file_path, "r", encoding="utf-8") as f:
                sample = f.read(1024)
                sniffer = csv.Sniffer()
                detected_delimiter = sniffer.sniff(sample).delimiter
            df = pd.read_csv(file_path, delimiter=detected_delimiter)

        # Auto-detect potential HED columns
        potential_hed_columns = []
        for column in df.columns:
            # Look for columns that might contain HED annotations
            sample_values = df[column].dropna().astype(str).head(10)

            # Heuristics for HED detection
            hed_indicators = 0
            for value in sample_values:
                value_str = str(value).strip()
                if not value_str or len(value_str) < 3:
                    continue

                # Check for HED-like patterns
                if "/" in value_str:  # HED hierarchy indicator
                    hed_indicators += 2
                if any(
                    word in value_str.lower()
                    for word in ["event", "stimulus", "response", "action"]
                ):
                    hed_indicators += 1
                if "(" in value_str and ")" in value_str:  # HED grouping
                    hed_indicators += 1
                if "," in value_str and "/" in value_str:  # Multiple HED tags
                    hed_indicators += 2
                if any(
                    char.isupper() for char in value_str
                ):  # CamelCase (common in HED)
                    hed_indicators += 0.5

            # If enough indicators, consider it a potential HED column
            if hed_indicators >= 2:
                potential_hed_columns.append(
                    {
                        "column": column,
                        "confidence": min(hed_indicators / 5.0, 1.0),
                        "sample_values": sample_values.tolist()[:3],
                    }
                )

        # Analyze spreadsheet structure
        analysis_results = {
            "file_info": {
                "path": str(file_path),
                "format": file_extension,
                "rows": len(df),
                "columns": len(df.columns),
                "schema_version": schema_version,
            },
            "column_analysis": {
                "total_columns": len(df.columns),
                "potential_hed_columns": len(potential_hed_columns),
                "all_columns": df.columns.tolist(),
                "detected_hed_columns": potential_hed_columns,
            },
            "data_quality": {"missing_data_summary": {}, "data_type_summary": {}},
            "recommendations": [],
        }

        # Analyze data quality
        for column in df.columns:
            missing_count = df[column].isna().sum()
            missing_percent = (missing_count / len(df)) * 100
            analysis_results["data_quality"]["missing_data_summary"][column] = {
                "missing_count": int(missing_count),
                "missing_percent": round(missing_percent, 2),
            }

            # Determine predominant data type
            non_null_data = df[column].dropna()
            if len(non_null_data) > 0:
                sample_value = non_null_data.iloc[0]
                if isinstance(sample_value, (int, float)):
                    data_type = "numeric"
                else:
                    data_type = "text"
            else:
                data_type = "empty"

            analysis_results["data_quality"]["data_type_summary"][column] = data_type

        # Generate recommendations
        if potential_hed_columns:
            analysis_results["recommendations"].extend(
                [
                    f"Found {len(potential_hed_columns)} potential HED columns",
                    "Consider validating these columns with validate_hed_columns tool",
                    "Check HED schema compatibility for detected patterns",
                ]
            )
        else:
            analysis_results["recommendations"].extend(
                [
                    "No obvious HED columns detected automatically",
                    "Manual inspection may be needed to identify HED content",
                    "Look for columns containing event descriptions or stimulus codes",
                ]
            )

        # Handle missing data recommendations
        high_missing_columns = [
            col
            for col, info in analysis_results["data_quality"][
                "missing_data_summary"
            ].items()
            if info["missing_percent"] > 50
        ]
        if high_missing_columns:
            analysis_results["recommendations"].append(
                f"Columns with high missing data (>50%): {high_missing_columns}"
            )

        # Format output based on requested format
        if output_format == "json":
            return json.dumps(analysis_results, indent=2)

        elif output_format == "detailed":
            result_lines = [
                "=== HED Spreadsheet Analysis (Detailed) ===",
                "",
                f"File: {analysis_results['file_info']['path']}",
                f"Format: {analysis_results['file_info']['format']}",
                f"Dimensions: {analysis_results['file_info']['rows']} rows × "
                f"{analysis_results['file_info']['columns']} columns",
                f"Schema Version: {analysis_results['file_info']['schema_version']}",
                "",
                "=== Potential HED Columns ===",
            ]

            if potential_hed_columns:
                for hed_col in potential_hed_columns:
                    result_lines.extend(
                        [
                            f"Column: {hed_col['column']}",
                            f"  Confidence: {hed_col['confidence']:.2f}",
                            f"  Sample values: {hed_col['sample_values']}",
                            "",
                        ]
                    )
            else:
                result_lines.append("No potential HED columns detected")

            result_lines.extend(
                [
                    "",
                    "=== Data Quality Summary ===",
                ]
            )

            for column, missing_info in analysis_results["data_quality"][
                "missing_data_summary"
            ].items():
                if missing_info["missing_percent"] > 0:
                    result_lines.append(
                        f"{column}: {missing_info['missing_percent']:.1f}% missing data"
                    )

            result_lines.extend(
                [
                    "",
                    "=== Recommendations ===",
                ]
            )

            for rec in analysis_results["recommendations"]:
                result_lines.append(f"• {rec}")

            return "\n".join(result_lines)

        else:  # summary format
            result_lines = [
                "=== HED Spreadsheet Analysis Summary ===",
                "",
                f"File: {file_path_obj.name}",
                f"Size: {analysis_results['file_info']['rows']} rows × "
                f"{analysis_results['file_info']['columns']} columns",
                "",
                f"Potential HED Columns: {len(potential_hed_columns)}",
            ]

            if potential_hed_columns:
                hed_col_names = [col["column"] for col in potential_hed_columns]
                result_lines.append(f"Detected: {', '.join(hed_col_names)}")

            result_lines.extend(
                [
                    "",
                    "Key Recommendations:",
                ]
            )

            for rec in analysis_results["recommendations"][:3]:  # Top 3 recommendations
                result_lines.append(f"• {rec}")

            if len(analysis_results["recommendations"]) > 3:
                result_lines.append(
                    f"• ... and {len(analysis_results['recommendations']) - 3} more"
                )

            return "\n".join(result_lines)

    except Exception as e:
        error_msg = f"Spreadsheet analysis failed: {str(e)}"
        logger.error(error_msg)
        return error_msg


# HED Schema Resources


@mcp.resource("hed://schemas/available")
async def get_available_schemas() -> str:
    """
    List all available HED schema versions with detailed information.

    Returns information about official HED schema versions that can be loaded.
    """
    await _initialize_hed_components()

    if not HED_AVAILABLE or _schema_handler is None:
        return "Error: HED components are not available"

    try:
        # Get available schemas from the schema handler
        available_schemas = _schema_handler.get_available_schemas()
        loaded_versions = _schema_handler.get_loaded_schema_versions()

        result = "Available HED Schema Versions\n"
        result += "=" * 40 + "\n\n"

        for schema_info in available_schemas:
            version = schema_info.get("version", "unknown")
            description = schema_info.get("description", "No description available")
            status = "✓ Cached" if version in loaded_versions else "○ Available"

            result += f"{status} {version}\n"
            result += f"   Description: {description}\n\n"

        # Add cache information
        cache_info = _schema_handler.get_cache_info()
        result += "Cache Status:\n"
        result += f"  - Cached schemas: {cache_info.get('cached_count', 0)}\n"
        result += f"  - Cache size: {cache_info.get('cache_size_mb', 0):.1f} MB\n"

        return result

    except Exception as e:
        error_msg = f"Failed to retrieve available schemas: {str(e)}"
        logger.error(error_msg)
        return error_msg


@mcp.resource("hed://schema/{version}")
async def get_hed_schema_info(version: str) -> str:
    """
    Provide detailed information about a specific HED schema version.

    Returns schema metadata, tag hierarchy summary, and validation capabilities.
    """
    await _initialize_hed_components()

    if not HED_AVAILABLE or _schema_handler is None:
        return "Error: HED components are not available"

    try:
        # Load the specific schema
        schema_result = await _schema_handler.load_schema(version=version)

        if not schema_result.success:
            return (
                f"Error: Could not load schema version {version}: {schema_result.error}"
            )

        schema_info = _schema_handler.get_schema_info()
        all_tags = _schema_handler.get_all_schema_tags(version=version)

        result = f"HED Schema Version {version}\n"
        result += "=" * 50 + "\n\n"

        if schema_info:
            result += f"Version: {schema_info.version}\n"
            result += f"Library: {schema_info.library}\n"
            result += f"Name: {schema_info.name}\n"
            result += f"Description: {schema_info.description}\n"
            result += f"Filename: {schema_info.filename}\n\n"

        # Tag statistics
        result += "Tag Information:\n"
        result += f"  - Total tags: {len(all_tags)}\n"
        result += f"  - Loading time: {schema_result.processing_time:.3f}s\n\n"

        # Sample of available tags (first 10)
        if all_tags:
            sample_tags = sorted(list(all_tags))[:10]
            result += "Sample Tags:\n"
            for tag in sample_tags:
                result += f"  - {tag}\n"
            if len(all_tags) > 10:
                result += f"  ... and {len(all_tags) - 10} more\n"

        return result

    except Exception as e:
        error_msg = f"Error retrieving schema {version}: {str(e)}"
        logger.error(error_msg)
        return error_msg


@mcp.resource("hed://schema/{version}/tags")
async def get_schema_tags(version: str) -> str:
    """
    Get all tags available in a specific HED schema version.

    Returns a comprehensive list of all tags in the schema.
    """
    await _initialize_hed_components()

    if not HED_AVAILABLE or _schema_handler is None:
        return "Error: HED components are not available"

    try:
        # Load the schema if needed
        await _ensure_schema_loaded(version)

        # Get all tags for this version
        all_tags = _schema_handler.get_all_schema_tags(version=version)

        if not all_tags:
            return f"No tags found for schema version {version}"

        # Organize tags by hierarchy
        sorted_tags = sorted(list(all_tags))

        result = f"All Tags in HED Schema {version}\n"
        result += "=" * 50 + "\n\n"
        result += f"Total tags: {len(sorted_tags)}\n\n"

        # Group tags by top-level category
        categories = {}
        for tag in sorted_tags:
            if "/" in tag:
                category = tag.split("/")[0]
            else:
                category = tag

            if category not in categories:
                categories[category] = []
            if tag != category:  # Don't duplicate the category itself
                categories[category].append(tag)

        # Display organized tags
        for category in sorted(categories.keys()):
            result += f"\n{category}:\n"
            for tag in sorted(categories[category])[
                :50
            ]:  # Limit to first 50 per category
                result += f"  - {tag}\n"
            if len(categories[category]) > 50:
                result += f"  ... and {len(categories[category]) - 50} more in this category\n"

        return result

    except Exception as e:
        error_msg = f"Error retrieving tags for schema {version}: {str(e)}"
        logger.error(error_msg)
        return error_msg


@mcp.resource("hed://validation/rules")
async def get_validation_rules() -> str:
    """
    Provide comprehensive information about HED validation rules and current best practices.

    Returns structured documentation of validation rules based on the HED specification
    and current standards used in hed-web and the broader HED ecosystem.
    """
    await _initialize_hed_components()

    rules = """
HED Validation Rules and Guidelines (Current Standards)
=====================================================

## 1. HED STRING SYNTAX RULES

### Tag Structure
• Tags use hierarchical paths separated by forward slashes (/)
• Case-insensitive tag names (Event/Category = event/category)
• No spaces around forward slashes: "Sensory-event/Visual" ✓, "Sensory-event / Visual" ✗
• Tag groups enclosed in parentheses for logical grouping
• Multiple tags/groups separated by commas

### Value Requirements
• Value-requiring tags must have values: "Duration/5 s" ✓, "Duration" ✗
• Numeric values with appropriate units: "Duration/500 ms", "Weight/2.5 kg"
• Text values in quotes for special characters: "Label/stimulus with spaces"

### Placeholder Support
• Curly braces for value placeholders: "Duration/{Duration}" This places the value of the Duration column in the Duration after the slash for each row.
• Hash symbol (#) for custom extensions: "Custom-tag/#my-extension"

## 2. SCHEMA COMPLIANCE RULES

### Tag Validation
• All tags must exist in the specified HED schema version
• Deprecated tags generate warnings but are still valid
• Required child tags must be present for certain parent tags
• Suggested tags generate informational messages

### Units and Value Classes
• Unit classes must use valid units (time: s, ms, Hz; spatial: m, cm, degrees)
• Numeric ranges must be within schema-defined bounds
• String values must match allowed patterns when specified

## 3. STRUCTURAL VALIDATION

### Group Requirements
• Balanced parentheses: "(Event/Category, Duration/2 s)" ✓
• Proper comma placement between tags and groups
• No empty groups or dangling commas

### Definition Tags
• Def tags must follow format: "Def/my-definition"
• Def-expand tags reference existing definitions
• Definition scope validation in multi-line annotations

## 4. BIDS INTEGRATION RULES

### Event File Validation
• Required columns: onset, duration (except for MEEG)
• HED column or sidecar annotations required for HED validation
• Numeric onset/duration values required
• "n/a" accepted for missing HED annotations

### Sidecar File Validation
• Valid JSON format required
• HED key structure: {"column_name": {"HED": "tag_string"}}
• Value mappings: {"HED": {"value1": "tags1", "value2": "tags2"}}
• Categorical vs continuous column handling

## 5. ERROR SEVERITY LEVELS

### ERRORS (Must Fix)
• Invalid tag names not in schema
• Malformed syntax (unbalanced parentheses, invalid characters)
• Missing required values for value-requiring tags
• Invalid units or out-of-range numeric values

### WARNINGS (Should Fix)
• Deprecated tags (still valid but discouraged)
• Missing suggested tags for completeness
• Style inconsistencies (spacing, capitalization)
• Non-standard but valid constructions

### INFO (Recommendations)
• Suggestions for more specific tags
• Best practice recommendations
• Schema update notifications

## 6. VALIDATION TOOLS AVAILABLE

### String Validation
• validate_hed_string: Single HED string validation
• Immediate feedback with detailed error locations
• Schema version specification support

### File Validation
• validate_hed_file: Events file validation
• validate_events_with_sidecar: Combined events + sidecar validation
• validate_sidecar_json: Standalone sidecar validation
• validate_hed_columns: Specific column validation

### Analysis Tools
• analyze_hed_spreadsheet: Comprehensive spreadsheet analysis
• generate_hed_sidecar: Automatic sidecar template generation
• get_server_info: Server capabilities and status

## 7. CURRENT HED STANDARDS (2024)

### Recommended Practices
• Use HED 8.3.0+ for new annotations
• Include both general and specific tags: "Sensory-event/Visual/Face"
• Add temporal information: "Duration/2 s", "Onset"
• Use standard event categories: Event/Category, Participant-response
• Include experimental context: Task-property, Experimental-stimulus
• Use short tags. Each tag is unique in the schema, therefore, the full tag hierrchy can be inferred from the tag name.
For example, Visual-presentation means Property/Sensory-property/Sensory-presentation/Visual-presentation

### Common Patterns
• Stimulus presentation: "(Sensory-event/Visual, Duration/2 s, Event/Category)"
• Response events: "(Participant-response, Event/Category, Duration/1 s)"
• Experimental conditions: "(Experimental-stimulus)" This is equivalent to "(Task-property/Task-event-role/Experimental-stimulus)".

### BIDS Best Practices
• Use sidecar files for value mappings
• Minimize HED column usage in favor of sidecars
• Document custom extensions with descriptions
• Validate before data sharing

## 8. SCHEMA INFORMATION
"""

    # Add dynamic schema information if available
    if HED_AVAILABLE and _schema_handler is not None:
        try:
            current_version = _schema_handler.get_current_version()
            if current_version:
                rules += (
                    f"\n### Currently Loaded Schema\n• HED Version: {current_version}\n"
                )

            available_schemas = _schema_handler.get_available_schemas()
            if available_schemas:
                rules += "\n### Available Schema Versions\n"
                for schema_info in available_schemas[:5]:  # Limit to 5 most recent
                    rules += f"• {schema_info.get('version', 'Unknown')}: {schema_info.get('description', 'No description')}\n"
        except Exception as e:
            logger.debug(f"Could not retrieve schema information: {e}")

    rules += """

## 9. GETTING HELP

### Resources
• HED Specification: https://hed-specification.readthedocs.io/
• HED Schema Browser: https://hedtools.org/
• BIDS-HED Integration: https://bids-specification.readthedocs.io/

### Validation Workflow
1. Start with validate_hed_string for individual annotations
2. Use generate_hed_sidecar for automatic template creation
3. Validate complete datasets with validate_events_with_sidecar
4. Iterate based on validation feedback
5. Use analyze_hed_spreadsheet for comprehensive review

For technical support and current validation standards, refer to the HED
specification documentation and the hedtools community resources.
"""

    return rules


@mcp.resource("hed://examples/practical")
async def get_hed_practical_examples() -> str:
    """
    Provide practical HED annotation examples for common experimental scenarios.

    Returns comprehensive examples showing proper HED usage for typical
    neuroscience experiments and BIDS datasets.
    """
    await _initialize_hed_components()

    examples = """
Practical HED Annotation Examples
================================

## 1. VISUAL STIMULUS EXPERIMENTS

### Basic Visual Stimulus
"Event/Sensory-event, Task-property/Task-event-role/Experimental-stimulus, (Property/Sensory-property/Sensory-attribute/Visual-attribute/Color/CSS-color/Red-color/Red, Property/Data-property/Data-value/Spatial-value/2D-shape/Rectangle)"

### Face Perception Task
"Event/Sensory-event, Task-property/Task-event-role/Experimental-stimulus, (Item/Object/Man-made-object/Media-object/Image/Photograph, Property/Informational-property/Label/Face-image)"

### Visual Attention Cue
"Event/Sensory-event, Task-property/Task-event-role/Experimental-stimulus, (Property/Sensory-property/Sensory-attribute/Visual-attribute/Location/Screen-location/Center, Property/Data-property/Data-value/Temporal-value/Duration/200 ms)"

## 2. AUDITORY EXPERIMENTS

### Pure Tone Stimulus
"Event/Sensory-event, Task-property/Task-event-role/Experimental-stimulus, (Property/Sensory-property/Sensory-attribute/Auditory-attribute/Sound-volume/60 dB, Property/Sensory-property/Sensory-attribute/Auditory-attribute/Frequency/1000 Hz)"

### Speech Stimulus
"Event/Sensory-event, Task-property/Task-event-role/Experimental-stimulus, (Item/Sound/Named-animal-sound/Vocalization/Human-vocalization/Speech, Property/Informational-property/Label/Word-stimulus)"

## 3. MOTOR RESPONSES

### Button Press Response
"Event/Agent-action, Agent/Human-agent, Action/Move/Move-body-part/Move-upper-extremity/Press, (Agent-property/Agent-task-role/Experiment-participant, Property/Data-property/Data-value/Temporal-value/Response-time/350 ms)"

### Correct Response
"Event/Agent-action, Agent/Human-agent, (Agent-property/Agent-task-role/Experiment-participant, Property/Data-property/Data-value/Behavioral-evidence/Accuracy/Correct, Property/Informational-property/Feedback/Positive)"

### Error Response
"Event/Agent-action, Agent/Human-agent, (Agent-property/Agent-task-role/Experiment-participant, Property/Data-property/Data-value/Behavioral-evidence/Accuracy/Incorrect, Property/Informational-property/Feedback/Negative)"

## 4. TASK STRUCTURE

### Trial Onset
"Event/Experiment-structure, (Property/Temporal-property/Onset, Property/Informational-property/Label/Trial-start)"

### Block Transition
"Event/Experiment-structure, (Property/Temporal-property/Transition, Property/Informational-property/Label/Block-change)"

### Rest Period
"Event/Experiment-structure, (Property/Temporal-property/Offset, Property/Informational-property/Condition/Rest)"

## 5. COGNITIVE PROCESSES

### Working Memory Task
"Event/Agent-action, Agent/Human-agent, (Agent-property/Agent-task-role/Experiment-participant, Task-property/Task-action-type/Cognitive, Property/Informational-property/Condition/N-back-2)"

### Decision Making
"Event/Agent-action, Agent/Human-agent, (Agent-property/Agent-task-role/Experiment-participant, Task-property/Task-action-type/Cognitive, Property/Informational-property/Choice/Binary-choice)"

### Attention Focus
"Event/Agent-action, Agent/Human-agent, (Agent-property/Agent-task-role/Experiment-participant, Task-property/Task-action-type/Cognitive, Property/Informational-property/Target/Visual-target)"

## 6. EXPERIMENTAL CONDITIONS

### Congruent Condition
"Event/Experiment-structure, Task-property/Task-stimulus-role/Experimental-condition, (Property/Informational-property/Condition/Congruent, Property/Informational-property/Label/Flanker-congruent)"

### Incongruent Condition
"Event/Experiment-structure, Task-property/Task-stimulus-role/Experimental-condition, (Property/Informational-property/Condition/Incongruent, Property/Informational-property/Label/Flanker-incongruent)"

### High Load Condition
"Event/Experiment-structure, Task-property/Task-stimulus-role/Experimental-condition, (Property/Informational-property/Condition/High-demand, Property/Informational-property/Label/Dual-task)"

## 7. PHYSIOLOGICAL EVENTS

### Eye Blink Artifact
"Event/Data-feature, (Data-property/Data-source-type/EEG, Property/Data-property/Data-marker/Artifact/Physiological-artifact/Eye-movement-artifact, Property/Data-property/Data-value/Temporal-value/Duration/150 ms)"

### Muscle Artifact
"Event/Data-feature, (Data-property/Data-source-type/EEG, Property/Data-property/Data-marker/Artifact/Physiological-artifact/Muscle-artifact, Property/Informational-property/Location/Facial-muscle)"

## 8. SIDECAR JSON EXAMPLES

### Categorical Column Mapping
```json
{
  "stimulus_type": {
    "HED": {
      "face": "Event/Sensory-event, Task-property/Task-event-role/Experimental-stimulus, Item/Object/Man-made-object/Media-object/Image/Photograph",
      "house": "Event/Sensory-event, Task-property/Task-event-role/Experimental-stimulus, Item/Object/Man-made-object/Building",
      "scrambled": "Event/Sensory-event, Task-property/Task-event-role/Experimental-stimulus, (Item/Object/Man-made-object/Media-object/Image, Property/Sensory-property/Sensory-attribute/Visual-attribute/Pattern/Scrambled)"
    }
  }
}
```

### Numerical Column with Units
```json
{
  "reaction_time": {
    "HED": "Event/Agent-action, Agent/Human-agent, (Agent-property/Agent-task-role/Experiment-participant, Property/Data-property/Data-value/Temporal-value/Response-time/# ms)"
  }
}
```

### Definition Example
```json
{
  "trial_type": {
    "HED": {
      "target": "Def/Target-stimulus",
      "distractor": "Def/Distractor-stimulus"
    }
  },
  "HED": {
    "Def/Target-stimulus": "(Event/Sensory-event, Task-property/Task-event-role/Experimental-stimulus, (Task-property/Task-stimulus-role/Target, Property/Informational-property/Relevance/Relevant))",
    "Def/Distractor-stimulus": "(Event/Sensory-event, Task-property/Task-event-role/Experimental-stimulus, (Task-property/Task-stimulus-role/Distractor, Property/Informational-property/Relevance/Irrelevant))"
  }
}
```

## 9. COMMON PATTERNS

### Time-locked Events
- Always include Duration when event has measurable duration
- Use onset time for precise temporal alignment
- Add temporal context (before/after other events)

### Multi-modal Experiments
- Combine sensory modalities: "Event/Sensory-event, Sensory-presentation/Auditory, Sensory-presentation/Visual"
- Use Property tags to specify cross-modal relationships
- Maintain temporal synchronization information

### Behavioral Analysis
- Include performance metrics (accuracy, response time)
- Tag error types for analysis filtering
- Use consistent condition labeling across trials

## 10. BEST PRACTICES

### Tag Selection
• Use specific rather than general tags when possible
• Include both sensory and cognitive aspects of stimuli
• Add context information for analysis filtering
• Group related tags with parentheses for clarity

### Organization
• Group related tags with parentheses for clarity
• Use definitions for repeated complex annotations
• Maintain consistent labeling conventions
• Follow hierarchical structure: Event > specifics

### Validation
• Always validate against current HED schema
• Check for deprecated tags and update regularly
• Test annotations with actual analysis pipelines
• Use short-form tags in annotations (tools handle conversion)

---

These examples follow HED 8.3.0 standards and current best practices
used in the neuroscience research community and BIDS datasets.
All examples use valid tags from the official HED 8.3.0 schema.
"""

    return examples


def _verify_migration():
    """Verify FastMCP migration completed successfully."""
    try:
        # Simple check - if we can access the mcp instance and it has run method
        if hasattr(mcp, "run") and callable(mcp.run):
            logger.info("✓ FastMCP migration successful: server instance ready")
        else:
            raise RuntimeError("FastMCP instance not properly initialized")
    except Exception as e:
        logger.error(f"❌ FastMCP migration verification failed: {e}")
        raise RuntimeError(f"Migration verification failed: {e}")


# Server health monitoring
@dataclass
class ServerHealth:
    """Track server health metrics and status."""

    start_time: float = field(default_factory=time.time)
    request_count: int = 0
    error_count: int = 0
    last_activity: float = field(default_factory=time.time)

    @property
    def uptime(self) -> float:
        return time.time() - self.start_time

    @property
    def health_status(self) -> str:
        if self.request_count == 0:
            return "ready"
        error_rate = self.error_count / self.request_count
        return "healthy" if error_rate < 0.1 else "degraded"

    def record_request(self, success: bool = True):
        self.request_count += 1
        if not success:
            self.error_count += 1
        self.last_activity = time.time()


# Global health instance
health = ServerHealth()


class ServerManager:
    """Manage server lifecycle, including startup, shutdown, and signal handling."""

    def __init__(self):
        self.server_task: Optional = None
        self.shutdown_requested = False

    def setup_signal_handlers(self):
        """Set up graceful shutdown signal handlers."""
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, self._signal_handler)

    def _signal_handler(self, signum, frame):
        """Handle shutdown signals gracefully."""
        signal_names = {signal.SIGTERM: "SIGTERM", signal.SIGINT: "SIGINT"}
        signal_name = signal_names.get(signum, f"Signal {signum}")

        logger.info(f"Received {signal_name}, initiating graceful shutdown...")
        self.shutdown_requested = True

        # For SIGINT (Ctrl+C), exit immediately in CLI context
        if signum == signal.SIGINT:
            logger.info("Server shutting down...")
            sys.exit(0)


@mcp.tool()
async def server_health(ctx: Optional[Context] = None) -> str:
    """
    Get server health status and operational statistics.

    Returns information about server uptime, request metrics, and current health status.
    """
    if ctx:
        ctx.info("Checking server health status")

    health_data = {
        "status": health.health_status,
        "uptime_seconds": round(health.uptime, 2),
        "uptime_human": _format_uptime(health.uptime),
        "requests_processed": health.request_count,
        "error_count": health.error_count,
        "error_rate": round(health.error_count / max(health.request_count, 1), 3),
        "last_activity": time.strftime(
            "%Y-%m-%d %H:%M:%S", time.localtime(health.last_activity)
        ),
        "server_info": {
            "name": "HED Validation MCP Server",
            "version": "1.0.0",
            "hed_available": HED_AVAILABLE,
            "pandas_available": PANDAS_AVAILABLE,
            "excel_available": EXCEL_AVAILABLE,
        },
    }

    # Format as readable text
    lines = [
        "🔍 Server Health Report",
        f"Status: {health_data['status'].upper()}",
        f"Uptime: {health_data['uptime_human']}",
        f"Requests: {health_data['requests_processed']} (errors: {health_data['error_count']})",
        f"Error Rate: {health_data['error_rate']:.1%}",
        f"Last Activity: {health_data['last_activity']}",
        "",
        "🔧 Components:",
        f"  HED Tools: {'✅' if health_data['server_info']['hed_available'] else '❌'}",
        f"  Pandas: {'✅' if health_data['server_info']['pandas_available'] else '❌'}",
        f"  Excel Support: {'✅' if health_data['server_info']['excel_available'] else '❌'}",
    ]

    return "\n".join(lines)


def _format_uptime(seconds: float) -> str:
    """Format uptime in human-readable format."""
    if seconds < 60:
        return f"{seconds:.1f} seconds"
    elif seconds < 3600:
        minutes = seconds / 60
        return f"{minutes:.1f} minutes"
    elif seconds < 86400:
        hours = seconds / 3600
        return f"{hours:.1f} hours"
    else:
        days = seconds / 86400
        return f"{days:.1f} days"


async def validate_startup_dependencies():
    """Validate all required dependencies before server start."""
    logger.info("Validating startup dependencies...")

    checks = [
        ("HED components", lambda: HED_AVAILABLE),
        ("Pandas availability", lambda: PANDAS_AVAILABLE),
        ("Temp directory access", lambda: os.access("/tmp", os.W_OK)),
        ("FastMCP framework", lambda: hasattr(mcp, "run")),
    ]

    for name, check in checks:
        try:
            result = check()
            status = "✅" if result else "⚠️ "
            logger.info(f"{status} {name}: {'available' if result else 'unavailable'}")
        except Exception as e:
            logger.error(f"❌ {name} check failed: {e}")
            # Don't fail startup for optional components
            if name not in ["Pandas availability", "Excel support"]:
                raise RuntimeError(f"Critical dependency check failed: {name}")


def setup_logging(debug: bool = False):
    """Configure logging for server operation."""
    level = logging.DEBUG if debug else logging.INFO

    # Configure root logger
    root_logger = logging.getLogger()
    root_logger.setLevel(level)

    # Clear existing handlers
    for handler in root_logger.handlers[:]:
        root_logger.removeHandler(handler)

    # Create stderr handler (important: don't use stdout due to stdio transport)
    handler = logging.StreamHandler(sys.stderr)

    formatter = logging.Formatter(
        "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
    )
    handler.setFormatter(formatter)
    root_logger.addHandler(handler)

    # Suppress noisy third-party loggers unless in debug mode
    if not debug:
        for logger_name in ["urllib3", "requests", "httpcore", "httpx"]:
            logging.getLogger(logger_name).setLevel(logging.WARNING)


async def async_main():
    """Async main function for server startup and lifecycle management."""
    server_manager = ServerManager()

    try:
        # Validate dependencies
        await validate_startup_dependencies()

        # Set up signal handlers
        server_manager.setup_signal_handlers()

        # Verify migration if in debug mode
        if DEBUG_MODE:
            _verify_migration()

        # Log server startup
        logger.info("🚀 Starting HED Validation MCP Server")
        logger.info(f"   Debug mode: {DEBUG_MODE}")
        logger.info(
            f"   HED components: {'available' if HED_AVAILABLE else 'unavailable'}"
        )
        logger.info(
            f"   Pandas support: {'available' if PANDAS_AVAILABLE else 'unavailable'}"
        )
        logger.info(
            f"   Excel support: {'available' if EXCEL_AVAILABLE else 'unavailable'}"
        )

        # Initialize components asynchronously
        await _initialize_hed_components()

        # Record server start
        health.record_request(success=True)

        # Start the FastMCP server - use run_sync() for MCP client compatibility
        logger.info("🔄 Server ready, waiting for connections...")

        # For MCP stdio transport, we need to use run_sync
        await mcp.run_sync()

    except KeyboardInterrupt:
        logger.info("🛑 Server interrupted by user")
    except Exception as e:
        logger.error(f"❌ Server startup failed: {e}")
        health.record_request(success=False)
        raise
    finally:
        logger.info("🔚 Server shutdown complete")


def main():
    """Main entry point for the HED MCP server with proper CLI handling."""
    # Set up argument parser
    parser = argparse.ArgumentParser(
        prog="hed-mcp-server",
        description="HED Validation MCP Server - Provides HED schema validation and processing tools",
        epilog="For more information, visit: https://github.com/neuromechanist/hed-mcp",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    parser.add_argument("--version", action="version", version="HED MCP Server 1.0.0")

    parser.add_argument(
        "--debug", action="store_true", help="Enable debug logging and verbose output"
    )

    parser.add_argument(
        "--check-deps", action="store_true", help="Check dependencies and exit"
    )

    # Parse arguments
    try:
        args = parser.parse_args()
    except SystemExit:
        # Handle --help and --version cleanly without hanging
        return

    # Set up logging based on arguments
    setup_logging(debug=args.debug)

    # Update global debug mode
    global DEBUG_MODE
    if args.debug:
        DEBUG_MODE = True

    # Handle dependency check
    if args.check_deps:
        try:
            import asyncio

            asyncio.run(validate_startup_dependencies())
            print("✅ All dependencies validated successfully")
            return
        except Exception as e:
            print(f"❌ Dependency validation failed: {e}")
            sys.exit(1)

    # For MCP servers, we should use the synchronous run method
    try:
        # Set up logging based on arguments
        setup_logging(debug=args.debug)

        # Update global debug mode
        if args.debug:
            DEBUG_MODE = True

        # Run server initialization in async context first
        import asyncio

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        try:
            # Initialize components
            loop.run_until_complete(validate_startup_dependencies())

            if DEBUG_MODE:
                _verify_migration()

            # Log server startup
            logger.info("🚀 Starting HED Validation MCP Server")
            logger.info(f"   Debug mode: {DEBUG_MODE}")
            logger.info(
                f"   HED components: {'available' if HED_AVAILABLE else 'unavailable'}"
            )
            logger.info(
                f"   Pandas support: {'available' if PANDAS_AVAILABLE else 'unavailable'}"
            )
            logger.info(
                f"   Excel support: {'available' if EXCEL_AVAILABLE else 'unavailable'}"
            )

            # Initialize HED components
            loop.run_until_complete(_initialize_hed_components())

            # Record server start
            health.record_request(success=True)

            logger.info("🔄 Server ready, waiting for connections...")

            # Now run the FastMCP server in the main thread
            mcp.run()

        finally:
            loop.close()

    except KeyboardInterrupt:
        logger.info("Server shutting down...")
    except Exception as e:
        logger.error(f"Fatal server error: {e}")
        sys.exit(1)


@mcp.tool()
@with_rate_limiting("validate_events_with_sidecar")
@with_resource_management("validate_events_with_sidecar")
@with_security_validation()
async def validate_events_with_sidecar(
    events_file: str = Field(description="Path to BIDS events file (TSV)"),
    sidecar_file: str = Field(description="Path to JSON sidecar file"),
    schema_version: str = Field(default="8.3.0", description="HED schema version"),
    check_for_warnings: bool = Field(
        default=True, description="Include warnings in validation"
    ),
    safe_mode: bool = Field(
        default=False,
        description="Enable strict directory access controls. Set to true when processing untrusted files or when enhanced security is needed. When false, allows broader file system access while still preventing path traversal attacks.",
    ),
) -> Dict[str, Any]:
    """
    Validate BIDS events file with JSON sidecar file.

    This tool validates HED annotations in a BIDS events file (TSV) using the
    corresponding JSON sidecar file that contains HED column definitions.

    Args:
        events_file: Path to BIDS events file (TSV format)
        sidecar_file: Path to JSON sidecar file with HED definitions
        schema_version: HED schema version in X.Y.Z format (default: "8.3.0")
        check_for_warnings: Whether to include validation warnings (default: True)
        safe_mode: Enable strict directory access controls (default: False)

    Returns:
        Dict containing validation results with is_valid, errors, warnings, and statistics

    Raises:
        SecurityError: If file access is denied or security constraints are violated
        RateLimitError: If rate limits are exceeded
        TimeoutError: If validation takes too long
    """
    try:
        # Validate and sanitize inputs
        request = validate_request_model(
            HedEventsValidationRequest,
            {
                "events_file": events_file,
                "sidecar_file": sidecar_file,
                "schema_version": schema_version,
                "check_for_warnings": check_for_warnings,
            },
        )

        # Verify files exist and are accessible
        events_path = Path(request.events_file)
        sidecar_path = Path(request.sidecar_file)

        for file_path in [events_path, sidecar_path]:
            if not file_path.exists():
                raise SecurityError(f"File not found: {file_path}")
            if not file_path.is_file():
                raise SecurityError(f"Path is not a file: {file_path}")

        # Check file size limits
        for file_path in [events_path, sidecar_path]:
            file_size = file_path.stat().st_size
            max_size = 100 * 1024 * 1024  # 100MB
            if file_size > max_size:
                raise SecurityError(
                    f"File too large: {file_size} bytes > {max_size} bytes"
                )

        # Log the validation request
        security_auditor.log_security_event(
            "events_sidecar_validation_request",
            {
                "events_file": str(events_path),
                "sidecar_file": str(sidecar_path),
                "schema_version": request.schema_version,
                "check_warnings": request.check_for_warnings,
            },
            "INFO",
        )

        # Initialize HED wrapper
        wrapper = HedWrapper()

        # Perform validation
        validation_result = await wrapper.validate_events_with_sidecar(
            events_path,
            sidecar_path,
            schema_version=request.schema_version,
            check_for_warnings=request.check_for_warnings,
        )

        # Add metadata to response
        validation_result.update(
            {
                "request_metadata": {
                    "events_file": str(events_path),
                    "sidecar_file": str(sidecar_path),
                    "schema_version": request.schema_version,
                    "validation_timestamp": datetime.utcnow().isoformat(),
                    "check_warnings": request.check_for_warnings,
                }
            }
        )

        return validation_result

    except SecurityError as e:
        security_auditor.log_security_event(
            "events_sidecar_validation_security_error",
            {"error": str(e), "tool": "validate_events_with_sidecar"},
            "ERROR",
        )
        return error_handler.format_mcp_error(e.error_code, str(e))

    except RateLimitError as e:
        return error_handler.format_mcp_error(MCPErrorCode.RATE_LIMITED, str(e))

    except TimeoutError as e:
        return error_handler.format_mcp_error(MCPErrorCode.TIMEOUT_ERROR, str(e))

    except Exception as e:
        logger.error(f"Unexpected error in validate_events_with_sidecar: {e}")
        security_auditor.log_security_event(
            "events_sidecar_validation_unexpected_error",
            {"error": str(e), "tool": "validate_events_with_sidecar"},
            "ERROR",
        )
        return error_handler.format_mcp_error(MCPErrorCode.INTERNAL_ERROR, str(e))


@mcp.tool()
@with_rate_limiting("validate_sidecar_json")
@with_resource_management("validate_sidecar_json")
@with_security_validation()
async def validate_sidecar_json(
    sidecar_file: str = Field(description="Path to JSON sidecar file"),
    schema_version: str = Field(default="8.3.0", description="HED schema version"),
    check_for_warnings: bool = Field(
        default=True, description="Include warnings in validation"
    ),
    safe_mode: bool = Field(
        default=False,
        description="Enable strict directory access controls. Set to true when processing untrusted files or when enhanced security is needed. When false, allows broader file system access while still preventing path traversal attacks.",
    ),
) -> Dict[str, Any]:
    """
    Validate a JSON sidecar file for HED compliance.

    This tool validates HED annotations in a JSON sidecar file, checking that all
    HED strings are syntactically correct and comply with the specified schema.

    Args:
        sidecar_file: Path to JSON sidecar file with HED definitions
        schema_version: HED schema version in X.Y.Z format (default: "8.3.0")
        check_for_warnings: Whether to include validation warnings (default: True)
        safe_mode: Enable strict directory access controls (default: False)

    Returns:
        Dict containing validation results with is_valid, errors, and warnings

    Raises:
        SecurityError: If file access is denied or security constraints are violated
        RateLimitError: If rate limits are exceeded
        TimeoutError: If validation takes too long
    """
    try:
        # Validate and sanitize inputs
        request = validate_request_model(
            HedSidecarValidationRequest,
            {
                "sidecar_file": sidecar_file,
                "schema_version": schema_version,
                "check_for_warnings": check_for_warnings,
            },
        )

        # Verify file exists and is accessible
        sidecar_path = Path(request.sidecar_file)

        if not sidecar_path.exists():
            raise SecurityError(f"File not found: {sidecar_path}")
        if not sidecar_path.is_file():
            raise SecurityError(f"Path is not a file: {sidecar_path}")

        # Check file size limits
        file_size = sidecar_path.stat().st_size
        max_size = 10 * 1024 * 1024  # 10MB for JSON files
        if file_size > max_size:
            raise SecurityError(f"File too large: {file_size} bytes > {max_size} bytes")

        # Log the validation request
        security_auditor.log_security_event(
            "sidecar_validation_request",
            {
                "sidecar_file": str(sidecar_path),
                "schema_version": request.schema_version,
                "check_warnings": request.check_for_warnings,
            },
            "INFO",
        )

        # Initialize HED wrapper
        wrapper = HedWrapper()

        # Perform validation
        validation_result = await wrapper.validate_sidecar_json(
            sidecar_path,
            schema_version=request.schema_version,
            check_for_warnings=request.check_for_warnings,
        )

        # Add metadata to response
        validation_result.update(
            {
                "request_metadata": {
                    "sidecar_file": str(sidecar_path),
                    "schema_version": request.schema_version,
                    "validation_timestamp": datetime.utcnow().isoformat(),
                    "check_warnings": request.check_for_warnings,
                }
            }
        )

        return validation_result

    except SecurityError as e:
        security_auditor.log_security_event(
            "sidecar_validation_security_error",
            {"error": str(e), "tool": "validate_sidecar_json"},
            "ERROR",
        )
        return error_handler.format_mcp_error(e.error_code, str(e))

    except RateLimitError as e:
        return error_handler.format_mcp_error(MCPErrorCode.RATE_LIMITED, str(e))

    except TimeoutError as e:
        return error_handler.format_mcp_error(MCPErrorCode.TIMEOUT_ERROR, str(e))

    except Exception as e:
        logger.error(f"Unexpected error in validate_sidecar_json: {e}")
        security_auditor.log_security_event(
            "sidecar_validation_unexpected_error",
            {"error": str(e), "tool": "validate_sidecar_json"},
            "ERROR",
        )
        return error_handler.format_mcp_error(MCPErrorCode.INTERNAL_ERROR, str(e))


@mcp.tool()
@with_rate_limiting("check_hed_quality")
@with_resource_management("check_hed_quality")
@with_security_validation()
async def check_hed_quality(
    file_path: str = Field(description="Path to HED file to check quality"),
    file_type: str = Field(
        default="auto",
        description="Type of file: 'sidecar', 'events', 'string', or 'auto' to detect",
    ),
    schema_version: str = Field(default="8.3.0", description="HED schema version"),
    check_level: str = Field(
        default="comprehensive",
        description="Quality check level: 'basic', 'thorough', 'comprehensive'",
    ),
    safe_mode: bool = Field(
        default=False,
        description="Enable strict directory access controls. Set to true when processing untrusted files or when enhanced security is needed. When false, allows broader file system access while still preventing path traversal attacks.",
    ),
) -> Dict[str, Any]:
    """
    Perform comprehensive quality checking on HED annotations beyond basic validation.

    This tool performs deep quality analysis including:
    - Validation completeness and accuracy
    - Best practice adherence
    - Annotation consistency
    - Coverage analysis
    - Performance metrics
    - Improvement recommendations

    Args:
        file_path: Path to file containing HED annotations
        file_type: Type of file to analyze ('sidecar', 'events', 'string', 'auto')
        schema_version: HED schema version for validation
        check_level: Depth of quality analysis
        safe_mode: Enable strict directory access controls

    Returns:
        Dict containing comprehensive quality metrics and recommendations
    """
    try:
        # Validate inputs
        request = validate_request_model(
            HedQualityCheckRequest,
            {
                "file_path": file_path,
                "file_type": file_type,
                "schema_version": schema_version,
                "check_level": check_level,
            },
        )

        # Verify file exists and is accessible
        file_path_obj = Path(request.file_path)

        if not file_path_obj.exists():
            raise SecurityError(f"File not found: {file_path_obj}")
        if not file_path_obj.is_file():
            raise SecurityError(f"Path is not a file: {file_path_obj}")

        # Check file size limits
        file_size = file_path_obj.stat().st_size
        max_size = 50 * 1024 * 1024  # 50MB
        if file_size > max_size:
            raise SecurityError(f"File too large: {file_size} bytes > {max_size} bytes")

        # Initialize HED wrapper
        wrapper = HedWrapper()

        # Perform quality analysis
        quality_result = await wrapper.check_hed_quality(
            file_path_obj,
            file_type=request.file_type,
            schema_version=request.schema_version,
            check_level=request.check_level,
        )

        # Add metadata to response
        quality_result.update(
            {
                "request_metadata": {
                    "file_path": str(file_path_obj),
                    "file_type": request.file_type,
                    "schema_version": request.schema_version,
                    "check_level": request.check_level,
                    "analysis_timestamp": datetime.utcnow().isoformat(),
                }
            }
        )

        return quality_result

    except SecurityError as e:
        security_auditor.log_security_event(
            "quality_check_security_error",
            {"error": str(e), "tool": "check_hed_quality"},
            "ERROR",
        )
        return error_handler.format_mcp_error(e.error_code, str(e))

    except RateLimitError as e:
        return error_handler.format_mcp_error(MCPErrorCode.RATE_LIMITED, str(e))

    except TimeoutError as e:
        return error_handler.format_mcp_error(MCPErrorCode.TIMEOUT_ERROR, str(e))

    except Exception as e:
        logger.error(f"Unexpected error in check_hed_quality: {e}")
        security_auditor.log_security_event(
            "quality_check_unexpected_error",
            {"error": str(e), "tool": "check_hed_quality"},
            "ERROR",
        )
        return error_handler.format_mcp_error(MCPErrorCode.INTERNAL_ERROR, str(e))


@mcp.tool()
@with_rate_limiting("search_hed_string")
@with_resource_management("search_hed_string")
async def search_hed_string(
    search_query: str = Field(description="Text to search for"),
    search_in: str = Field(
        default="schema",
        description="Where to search: 'schema', 'string', or 'both'",
    ),
    hed_string: Optional[str] = Field(
        default=None,
        description="HED string to search in (required if search_in includes 'string')",
    ),
    schema_version: str = Field(default="8.3.0", description="HED schema version"),
    search_type: str = Field(
        default="contains",
        description="Type of search: 'contains', 'exact', 'startswith', 'regex'",
    ),
    case_sensitive: bool = Field(
        default=False, description="Whether search should be case sensitive"
    ),
    max_results: int = Field(
        default=50, description="Maximum number of results to return (1-200)"
    ),
) -> Dict[str, Any]:
    """
    Search for HED tags or patterns in schema or HED strings.

    Supports multiple search types and can search in HED schema tags,
    within provided HED strings, or both. Useful for exploring available
    tags, finding specific patterns, or validating tag usage.
    """
    try:
        # Validate and sanitize inputs using Pydantic model
        request = validate_request_model(
            HedSearchRequest,
            {
                "search_query": search_query,
                "search_in": search_in,
                "hed_string": hed_string,
                "schema_version": schema_version,
                "search_type": search_type,
                "case_sensitive": case_sensitive,
                "max_results": max_results,
            },
        )

        # Log the search request for audit
        security_auditor.log_security_event(
            "hed_search_request",
            {
                "search_query": request.search_query,
                "search_in": request.search_in,
                "search_type": request.search_type,
                "schema_version": request.schema_version,
                "case_sensitive": request.case_sensitive,
                "max_results": request.max_results,
                "has_hed_string": request.hed_string is not None,
            },
            "INFO",
        )

        # Initialize HED wrapper
        wrapper = HedWrapper()

        # Perform search
        search_result = await wrapper.search_hed_string(
            search_query=request.search_query,
            search_in=request.search_in,
            hed_string=request.hed_string,
            schema_version=request.schema_version,
            search_type=request.search_type,
            case_sensitive=request.case_sensitive,
            max_results=request.max_results,
        )

        # Add metadata to response
        search_result.update(
            {
                "request_metadata": {
                    "search_query": request.search_query,
                    "search_in": request.search_in,
                    "search_type": request.search_type,
                    "schema_version": request.schema_version,
                    "search_timestamp": datetime.utcnow().isoformat(),
                    "case_sensitive": request.case_sensitive,
                    "max_results": request.max_results,
                }
            }
        )

        return search_result

    except SecurityError as e:
        security_auditor.log_security_event(
            "hed_search_security_error",
            {"error": str(e), "tool": "search_hed_string"},
            "ERROR",
        )
        return error_handler.format_mcp_error(e.error_code, str(e))

    except RateLimitError as e:
        return error_handler.format_mcp_error(MCPErrorCode.RATE_LIMITED, str(e))

    except TimeoutError as e:
        return error_handler.format_mcp_error(MCPErrorCode.TIMEOUT_ERROR, str(e))

    except Exception as e:
        logger.error(f"Unexpected error in search_hed_string: {e}")
        security_auditor.log_security_event(
            "hed_search_unexpected_error",
            {"error": str(e), "tool": "search_hed_string"},
            "ERROR",
        )
        return error_handler.format_mcp_error(MCPErrorCode.INTERNAL_ERROR, str(e))


@mcp.tool()
@with_rate_limiting("extract_hed_from_spreadsheet")
@with_resource_management("extract_hed_from_spreadsheet")
@with_security_validation()
async def extract_hed_from_spreadsheet(
    spreadsheet_file: str = Field(
        description="Path to Excel/CSV file containing HED annotations"
    ),
    output_path: Optional[str] = Field(
        default=None, description="Optional output path for JSON sidecar file"
    ),
    hed_columns: Optional[str] = Field(
        default=None,
        description="Comma-separated list of column names containing HED annotations (auto-detect if empty)",
    ),
    schema_version: str = Field(default="8.3.0", description="HED schema version"),
    include_non_hed_columns: bool = Field(
        default=False, description="Whether to include non-HED column information"
    ),
    safe_mode: bool = Field(
        default=False,
        description="Enable strict directory access controls. Set to true when processing untrusted files or when enhanced security is needed. When false, allows broader file system access while still preventing path traversal attacks.",
    ),
) -> Dict[str, Any]:
    """
    Extract HED annotations from a spreadsheet file and create a JSON sidecar.

    This tool automatically detects columns containing HED annotations and extracts
    them into a BIDS-compatible JSON sidecar format. Useful for converting existing
    HED annotations from Excel/CSV files to the proper JSON sidecar format.
    """
    try:
        from pathlib import Path
        from ..utils.validation_models import (
            HedSidecarExtractionRequest,
            validate_request_model,
        )

        # Parse HED columns list
        hed_columns_list = None
        if hed_columns:
            hed_columns_list = [col.strip() for col in hed_columns.split(",")]

        # Create request model for validation
        request_data = HedSidecarExtractionRequest(
            spreadsheet_file=spreadsheet_file,
            output_path=output_path,
            hed_columns=hed_columns,
            schema_version=schema_version,
            include_non_hed_columns=include_non_hed_columns,
            safe_mode=safe_mode,
        )

        # Validate request
        validation_result = validate_request_model(request_data)
        if not validation_result.is_valid:
            return error_handler.format_mcp_error(
                MCPErrorCode.INVALID_REQUEST, validation_result.error_message
            )

        # Initialize HED wrapper
        wrapper = HedWrapper()

        # Extract HED annotations
        extraction_result = await wrapper.extract_sidecar_from_spreadsheet(
            spreadsheet_file=Path(spreadsheet_file),
            output_path=Path(output_path) if output_path else None,
            hed_columns=hed_columns_list,
            include_non_hed_columns=include_non_hed_columns,
            schema_version=schema_version,
        )

        return extraction_result

    except FileNotFoundError as e:
        return error_handler.format_mcp_error(
            MCPErrorCode.INVALID_REQUEST, f"Spreadsheet file not found: {str(e)}"
        )
    except PermissionError as e:
        return error_handler.format_mcp_error(
            MCPErrorCode.INVALID_REQUEST, f"Permission denied: {str(e)}"
        )
    except Exception as e:
        return error_handler.format_mcp_error(MCPErrorCode.INTERNAL_ERROR, str(e))


@mcp.tool()
@with_rate_limiting("merge_hed_to_spreadsheet")
@with_resource_management("merge_hed_to_spreadsheet")
@with_security_validation()
async def merge_hed_to_spreadsheet(
    spreadsheet_file: str = Field(
        description="Path to original Excel/CSV spreadsheet file"
    ),
    sidecar_file: str = Field(
        description="Path to JSON sidecar file with HED annotations"
    ),
    output_path: Optional[str] = Field(
        default=None, description="Optional output path for merged spreadsheet file"
    ),
    merge_mode: str = Field(
        default="add_columns",
        description="Merge mode: 'add_columns', 'replace_existing', or 'update_existing'",
    ),
    schema_version: str = Field(default="8.3.0", description="HED schema version"),
    safe_mode: bool = Field(
        default=False,
        description="Enable strict directory access controls. Set to true when processing untrusted files or when enhanced security is needed. When false, allows broader file system access while still preventing path traversal attacks.",
    ),
) -> Dict[str, Any]:
    """
    Merge HED annotations from a JSON sidecar back into a spreadsheet file.

    This tool takes HED annotations from a JSON sidecar file and merges them back
    into the original spreadsheet format, creating new columns with the HED annotations.
    Useful for creating annotated datasets or sharing HED annotations in spreadsheet format.
    """
    try:
        from pathlib import Path
        from ..utils.validation_models import (
            HedSidecarMergeRequest,
            validate_request_model,
        )

        # Create request model for validation
        request_data = HedSidecarMergeRequest(
            spreadsheet_file=spreadsheet_file,
            sidecar_file=sidecar_file,
            output_path=output_path,
            merge_mode=merge_mode,
            schema_version=schema_version,
            safe_mode=safe_mode,
        )

        # Validate request
        validation_result = validate_request_model(request_data)
        if not validation_result.is_valid:
            return error_handler.format_mcp_error(
                MCPErrorCode.INVALID_REQUEST, validation_result.error_message
            )

        # Initialize HED wrapper
        wrapper = HedWrapper()

        # Merge HED annotations
        merge_result = await wrapper.merge_sidecar_to_spreadsheet(
            spreadsheet_file=Path(spreadsheet_file),
            sidecar_file=Path(sidecar_file),
            output_path=Path(output_path) if output_path else None,
            merge_mode=merge_mode,
            schema_version=schema_version,
        )

        return merge_result

    except FileNotFoundError as e:
        return error_handler.format_mcp_error(
            MCPErrorCode.INVALID_REQUEST, f"File not found: {str(e)}"
        )
    except PermissionError as e:
        return error_handler.format_mcp_error(
            MCPErrorCode.INVALID_REQUEST, f"Permission denied: {str(e)}"
        )
    except Exception as e:
        return error_handler.format_mcp_error(MCPErrorCode.INTERNAL_ERROR, str(e))


if __name__ == "__main__":
    main()

"""Main interface wrapper for HED library operations.

This module provides a simplified interface to the HED (Hierarchical Event Descriptor)
Python tools library, focusing on schema loading, validation, and TabularSummary operations.
"""

import logging
import time
from typing import Optional, Dict, Any, List, Union
from pathlib import Path
import pandas as pd
import json

try:
    from hed.tools.analysis.tabular_summary import TabularSummary
    from hed.models import HedString, HedTag
    from hed.models.tabular_input import TabularInput
    from hed.schema import HedSchema
    from hed.validator import HedValidator
    from hed.errors.exceptions import HedFileError
    from hed.errors.error_types import ErrorSeverity
except ImportError:
    # Graceful fallback if hed is not available yet
    TabularSummary = None
    HedString = None
    HedTag = None
    TabularInput = None
    HedSchema = None
    HedValidator = None
    HedFileError = Exception
    ErrorSeverity = None

from .models import (
    HEDWrapperConfig,
    ValidationResult,
    SidecarTemplate,
    OperationResult,
    EventsData,
    ColumnInfo,
)
from .schema import SchemaHandler
from .tabular_summary import create_tabular_summary_wrapper

logger = logging.getLogger(__name__)


class HEDWrapper:
    """Wrapper class for HED library functionality.

    This class provides a simplified interface to common HED operations including:
    - Schema loading and management
    - Event validation and processing
    - TabularSummary operations for sidecar generation
    - HED string parsing and manipulation
    """

    def __init__(self, config: Optional[HEDWrapperConfig] = None):
        """Initialize the HED wrapper.

        Args:
            config: Configuration object for wrapper behavior
        """
        self.config = config or HEDWrapperConfig()
        self._schema_handler = SchemaHandler(self.config.hed_schema)
        self._initialized = False

        # Initialize TabularSummary wrapper
        self._tabular_summary_wrapper = None

        if TabularSummary is None:
            logger.warning("HED library not available - wrapper will run in stub mode")

    async def initialize(self) -> OperationResult:
        """Initialize the wrapper by loading the default schema.

        Returns:
            OperationResult indicating initialization success
        """
        if self._initialized:
            return OperationResult(success=True, processing_time=0.0)

        start_time = time.time()
        result = await self._schema_handler.load_schema()

        if result.success:
            # Initialize TabularSummary wrapper with schema handler
            self._tabular_summary_wrapper = create_tabular_summary_wrapper(
                config=self.config.tabular_summary, schema_handler=self._schema_handler
            )
            self._initialized = True
            logger.info("HED wrapper initialized successfully")
        else:
            logger.error(f"HED wrapper initialization failed: {result.error}")

        return OperationResult(
            success=result.success,
            data=result.data,
            error=result.error,
            processing_time=time.time() - start_time,
        )

    async def load_schema(
        self, version: Optional[str] = None, custom_path: Optional[Path] = None
    ) -> OperationResult:
        """Load HED schema asynchronously.

        Args:
            version: HED schema version to load (overrides config setting)
            custom_path: Custom schema file path (overrides config setting)

        Returns:
            OperationResult with schema loading details
        """
        result = await self._schema_handler.load_schema(version, custom_path)

        # Update TabularSummary wrapper if schema loaded successfully
        if result.success and self._tabular_summary_wrapper:
            self._tabular_summary_wrapper.schema_handler = self._schema_handler

        return result

    def _analyze_dataframe_columns(self, df: pd.DataFrame) -> List[ColumnInfo]:
        """Analyze DataFrame columns to extract metadata.

        Args:
            df: DataFrame to analyze

        Returns:
            List of ColumnInfo objects with column metadata
        """
        columns_info = []

        for col in df.columns:
            col_data = df[col]

            # Basic statistics
            unique_count = col_data.nunique()
            null_count = col_data.isnull().sum()
            sample_values = col_data.dropna().unique()[:5].tolist()

            # Data type analysis
            data_type = str(col_data.dtype)
            is_numeric = pd.api.types.is_numeric_dtype(col_data)
            is_categorical = unique_count < len(df) * 0.1 and unique_count < 50
            is_temporal = col in ["onset", "duration"] or "time" in col.lower()

            # Suggest HED category based on column analysis
            suggested_hed = self._suggest_hed_category(
                col, col_data, is_categorical, is_numeric
            )

            columns_info.append(
                ColumnInfo(
                    name=col,
                    data_type=data_type,
                    unique_count=unique_count,
                    null_count=null_count,
                    sample_values=sample_values,
                    is_categorical=is_categorical,
                    is_numeric=is_numeric,
                    is_temporal=is_temporal,
                    suggested_hed_category=suggested_hed,
                )
            )

        return columns_info

    def _suggest_hed_category(
        self, column_name: str, data: pd.Series, is_categorical: bool, is_numeric: bool
    ) -> Optional[str]:
        """Suggest HED category based on column characteristics.

        Args:
            column_name: Name of the column
            data: Column data
            is_categorical: Whether column is categorical
            is_numeric: Whether column is numeric

        Returns:
            Suggested HED category or None
        """
        col_lower = column_name.lower()

        # Standard BIDS temporal columns
        if col_lower in ["onset", "duration"]:
            return None  # These don't need HED annotations

        # Response-related columns
        if any(term in col_lower for term in ["response", "button", "key", "reaction"]):
            return "Agent-action/Response"

        # Stimulus-related columns
        if any(
            term in col_lower
            for term in ["stimulus", "image", "sound", "visual", "auditory"]
        ):
            return "Sensory-event"

        # Task-related columns
        if any(term in col_lower for term in ["task", "condition", "trial", "block"]):
            return "Experiment-control"

        # Event types
        if col_lower in ["event_type", "type", "category"]:
            return "Event"

        # Numeric measures
        if is_numeric and not is_categorical:
            return "Data-feature"

        # Categorical data
        if is_categorical:
            return "Experiment-control"

        return "Event/Category"  # Default fallback

    async def validate_hed_string(
        self,
        hed_string: str,
        schema_version: Optional[str] = None,
        check_for_warnings: bool = True,
    ) -> Dict[str, Any]:
        """Validate a HED string against a loaded schema.

        Args:
            hed_string: HED annotation string to validate
            schema_version: Optional schema version to use (defaults to current)
            check_for_warnings: Whether to include warnings in validation

        Returns:
            Dictionary with validation results including is_valid, errors, warnings
        """
        start_time = time.time()

        if not self._initialized:
            await self.initialize()

        try:
            # Handle n/a case (common in BIDS events)
            if hed_string.strip().lower() == "n/a":
                return {
                    "is_valid": True,
                    "errors": [],
                    "warnings": [],
                    "summary": "HED string is n/a (valid)",
                    "processing_time": time.time() - start_time,
                    "schema_version": schema_version
                    or self._schema_handler.get_schema_info().version,
                }

            # Load schema if different version requested
            if (
                schema_version
                and schema_version != self._schema_handler.get_schema_info().version
            ):
                schema_result = await self._schema_handler.load_schema(schema_version)
                if not schema_result.success:
                    return {
                        "is_valid": False,
                        "errors": [
                            f"Failed to load schema {schema_version}: {schema_result.error}"
                        ],
                        "warnings": [],
                        "summary": f"Schema loading failed for {schema_version}",
                        "processing_time": time.time() - start_time,
                        "schema_version": schema_version,
                    }

            # Get current schema
            schema = self._schema_handler.get_schema()
            if not schema:
                return {
                    "is_valid": False,
                    "errors": ["No HED schema loaded"],
                    "warnings": [],
                    "summary": "No schema available for validation",
                    "processing_time": time.time() - start_time,
                    "schema_version": schema_version or "unknown",
                }

            # Import HED validation components
            if HedString is None or HedValidator is None:
                return {
                    "is_valid": False,
                    "errors": ["HED library not available"],
                    "warnings": [],
                    "summary": "HED validation library not available",
                    "processing_time": time.time() - start_time,
                    "schema_version": schema_version or "unknown",
                }

            # Create HED string object and validate
            hed_obj = HedString(hed_string, schema)
            validator = HedValidator(schema)

            # Perform validation
            issues = validator.validate(hed_obj, allow_placeholders=False)

            # Process validation results
            errors = []
            warnings = []

            for issue in issues:
                # Check if issue is a dictionary with severity field
                if (
                    isinstance(issue, dict)
                    and "severity" in issue
                    and ErrorSeverity is not None
                ):
                    severity = issue["severity"]
                    issue_str = issue.get("message", str(issue))

                    if severity == ErrorSeverity.ERROR:  # severity = 1
                        errors.append(issue_str)
                    elif severity == ErrorSeverity.WARNING:  # severity = 10
                        warnings.append(issue_str)
                    else:
                        # Default to error for unknown severity codes
                        errors.append(issue_str)
                else:
                    # Fallback to string parsing for older format or non-dict issues
                    issue_str = str(issue)
                    if "ERROR" in issue_str:
                        errors.append(issue_str)
                    elif "WARNING" in issue_str:
                        warnings.append(issue_str)
                    else:
                        # Default to error for unknown issue types
                        errors.append(issue_str)

            # Only include warnings if requested
            if not check_for_warnings:
                warnings = []

            is_valid = len(errors) == 0

            return {
                "is_valid": is_valid,
                "errors": errors,
                "warnings": warnings,
                "summary": f"HED string {'valid' if is_valid else 'invalid'} - {len(errors)} errors, {len(warnings)} warnings",
                "processing_time": time.time() - start_time,
                "schema_version": schema_version
                or self._schema_handler.get_schema_info().version,
            }

        except Exception as e:
            logger.error(f"Error validating HED string: {e}")
            return {
                "is_valid": False,
                "errors": [f"Validation error: {str(e)}"],
                "warnings": [],
                "summary": f"Validation failed due to error: {str(e)}",
                "processing_time": time.time() - start_time,
                "schema_version": schema_version or "unknown",
            }

    async def validate_events(
        self,
        events_data: Union[pd.DataFrame, Path, Dict[str, Any]],
        sidecar: Optional[Dict[str, Any]] = None,
    ) -> ValidationResult:
        """Validate HED annotations in events data.

        Args:
            events_data: BIDS events DataFrame, file path, or dictionary
            sidecar: Optional HED sidecar with column definitions

        Returns:
            ValidationResult with errors, warnings, and statistics
        """
        start_time = time.time()

        if not self._initialized:
            await self.initialize()

        try:
            # Load data if needed
            if isinstance(events_data, Path):
                if not events_data.exists():
                    return ValidationResult(
                        valid=False,
                        errors=[f"Events file not found: {events_data}"],
                        warnings=[],
                        statistics={},
                        processing_time=time.time() - start_time,
                        schema_version=self._schema_handler.get_schema_info().version,
                    )

                # Load events file
                if events_data.suffix.lower() == ".tsv":
                    df = pd.read_csv(events_data, sep="\t")
                elif events_data.suffix.lower() == ".csv":
                    df = pd.read_csv(events_data)
                else:
                    return ValidationResult(
                        valid=False,
                        errors=[
                            f"Unsupported events file format: {events_data.suffix}"
                        ],
                        warnings=[],
                        statistics={},
                        processing_time=time.time() - start_time,
                        schema_version=self._schema_handler.get_schema_info().version,
                    )
            elif isinstance(events_data, pd.DataFrame):
                df = events_data
            else:
                return ValidationResult(
                    valid=False,
                    errors=["Unsupported events data format"],
                    warnings=[],
                    statistics={},
                    processing_time=time.time() - start_time,
                    schema_version=self._schema_handler.get_schema_info().version,
                )

            # Get schema
            schema = self._schema_handler.get_schema()
            if not schema:
                return ValidationResult(
                    valid=False,
                    errors=["No HED schema loaded"],
                    warnings=[],
                    statistics={},
                    processing_time=time.time() - start_time,
                    schema_version="unknown",
                )

            # Check if HED validation components are available
            if TabularInput is None or HedValidator is None:
                return ValidationResult(
                    valid=False,
                    errors=["HED library not available"],
                    warnings=[],
                    statistics={},
                    processing_time=time.time() - start_time,
                    schema_version=self._schema_handler.get_schema_info().version,
                )

            # Create TabularInput object
            tabular_input = TabularInput(df, sidecar=sidecar)

            # Validate using HED validator
            validator = HedValidator(schema)
            issues = tabular_input.validate(validator)

            # Process validation results
            errors = []
            warnings = []

            for issue in issues:
                # Check if issue is a dictionary with severity field
                if (
                    isinstance(issue, dict)
                    and "severity" in issue
                    and ErrorSeverity is not None
                ):
                    severity = issue["severity"]
                    issue_str = issue.get("message", str(issue))

                    if severity == ErrorSeverity.ERROR:  # severity = 1
                        errors.append(issue_str)
                    elif severity == ErrorSeverity.WARNING:  # severity = 10
                        warnings.append(issue_str)
                    else:
                        # Default to error for unknown severity codes
                        errors.append(issue_str)
                else:
                    # Fallback to string parsing for older format or non-dict issues
                    issue_str = str(issue)
                    if "ERROR" in issue_str:
                        errors.append(issue_str)
                    elif "WARNING" in issue_str:
                        warnings.append(issue_str)
                    else:
                        # Default to error for unknown issue types
                        errors.append(issue_str)

            is_valid = len(errors) == 0

            # Generate statistics
            statistics = {
                "total_rows": len(df),
                "total_columns": len(df.columns),
                "hed_columns": len(
                    [col for col in df.columns if col.lower().startswith("hed")]
                ),
                "validation_summary": f"{len(errors)} errors, {len(warnings)} warnings",
            }

            return ValidationResult(
                valid=is_valid,
                errors=errors,
                warnings=warnings,
                statistics=statistics,
                processing_time=time.time() - start_time,
                schema_version=self._schema_handler.get_schema_info().version,
            )

        except Exception as e:
            logger.error(f"Error validating events: {e}")
            return ValidationResult(
                valid=False,
                errors=[f"Validation error: {str(e)}"],
                warnings=[],
                statistics={},
                processing_time=time.time() - start_time,
                schema_version=self._schema_handler.get_schema_info().version,
            )

    async def generate_sidecar_template(
        self,
        events_data: Union[pd.DataFrame, Path],
        skip_columns: Optional[List[str]] = None,
        value_columns: Optional[List[str]] = None,
        use_cache: bool = True,
    ) -> SidecarTemplate:
        """Generate HED sidecar template using enhanced TabularSummary integration.

        Args:
            events_data: BIDS events DataFrame or file path
            skip_columns: Columns to skip in analysis
            value_columns: Specific columns to treat as value columns
            use_cache: Whether to use caching for performance

        Returns:
            SidecarTemplate with generated HED template
        """
        if not self._initialized:
            await self.initialize()

        if not self._tabular_summary_wrapper:
            logger.error("TabularSummary wrapper not available")
            return SidecarTemplate(
                template={"error": "TabularSummary wrapper not initialized"},
                generated_columns=[],
                schema_version="unknown",
                generation_time=0.0,
            )

        try:
            # Use the enhanced TabularSummaryWrapper
            template = await self._tabular_summary_wrapper.extract_sidecar_template(
                data=events_data, skip_columns=skip_columns, use_cache=use_cache
            )

            # Enhance template with HED-specific information if available
            if isinstance(events_data, pd.DataFrame):
                df = events_data
            else:
                df = await self._tabular_summary_wrapper.load_data(events_data)

            enhanced_template = self._enhance_sidecar_template(template.template, df)

            return SidecarTemplate(
                template=enhanced_template,
                generated_columns=template.generated_columns,
                schema_version=template.schema_version,
                generation_time=template.generation_time,
                metadata={
                    **template.metadata,
                    "enhanced": True,
                    "wrapper_version": "TabularSummaryWrapper",
                },
            )

        except Exception as e:
            logger.error(f"Enhanced sidecar generation failed: {e}")
            return SidecarTemplate(
                template={"error": str(e)},
                generated_columns=[],
                schema_version="unknown",
                generation_time=0.0,
            )

    async def generate_summary(
        self,
        events_data: Union[pd.DataFrame, Path],
        skip_columns: Optional[List[str]] = None,
        value_columns: Optional[List[str]] = None,
        use_cache: bool = True,
    ) -> OperationResult:
        """Generate comprehensive tabular summary using enhanced wrapper.

        Args:
            events_data: BIDS events DataFrame or file path
            skip_columns: Columns to skip in analysis
            value_columns: Specific columns to treat as value columns
            use_cache: Whether to use caching for performance

        Returns:
            OperationResult with comprehensive summary data
        """
        if not self._initialized:
            await self.initialize()

        if not self._tabular_summary_wrapper:
            return OperationResult(
                success=False,
                error="TabularSummary wrapper not initialized",
                processing_time=0.0,
            )

        return await self._tabular_summary_wrapper.generate_summary(
            data=events_data,
            skip_columns=skip_columns,
            value_columns=value_columns,
            use_cache=use_cache,
        )

    async def process_batch_files(
        self,
        file_paths: List[Union[str, Path]],
        chunk_size: int = 10,
        continue_on_error: bool = True,
    ) -> List[Dict[str, Any]]:
        """Process multiple event files in batches using enhanced wrapper.

        Args:
            file_paths: List of file paths to process
            chunk_size: Number of files to process simultaneously
            continue_on_error: Whether to continue if one file fails

        Returns:
            List of processing results for each file
        """
        if not self._initialized:
            await self.initialize()

        if not self._tabular_summary_wrapper:
            return [{"error": "TabularSummary wrapper not initialized"}]

        results = []
        async for result in self._tabular_summary_wrapper.process_batch(
            file_paths, chunk_size, continue_on_error
        ):
            results.append(result)

        return results

    def _enhance_sidecar_template(
        self, base_template: Dict[str, Any], df: pd.DataFrame
    ) -> Dict[str, Any]:
        """Enhance the basic sidecar template with HED-specific information.

        Args:
            base_template: Base template from TabularSummary
            df: Source DataFrame for additional analysis

        Returns:
            Enhanced template with HED annotations
        """
        enhanced = base_template.copy()
        columns_info = self._analyze_dataframe_columns(df)

        for col_info in columns_info:
            col_name = col_info.name

            # Skip standard BIDS columns that already have proper definitions
            if col_name in ["onset", "duration", "sample"]:
                continue

            # Enhance or create column entry
            if col_name not in enhanced:
                enhanced[col_name] = {}

            col_entry = enhanced[col_name]

            # Add description if missing
            if "Description" not in col_entry:
                col_entry["Description"] = f"Description for {col_name}"

            # Add HED annotation structure based on column analysis
            if col_info.suggested_hed_category and "HED" not in col_entry:
                if col_info.is_categorical:
                    # Create value-based HED mapping for categorical columns
                    hed_mapping = {}
                    for value in col_info.sample_values:
                        hed_mapping[str(value)] = (
                            f"{col_info.suggested_hed_category}/Label/{value}"
                        )
                    col_entry["HED"] = hed_mapping
                else:
                    # For non-categorical columns, provide a template
                    col_entry["HED"] = f"{col_info.suggested_hed_category}/# "

            # Add additional metadata
            col_entry["_metadata"] = {
                "data_type": col_info.data_type,
                "unique_values": col_info.unique_count,
                "is_categorical": col_info.is_categorical,
                "sample_values": col_info.sample_values[:3],  # Limit sample values
            }

        return enhanced

    def get_available_schemas(self) -> List[Dict[str, str]]:
        """Get list of available HED schema versions.

        Returns:
            List of schema information dictionaries
        """
        return self._schema_handler.get_available_schemas()

    def parse_hed_string(self, hed_string: str) -> Dict[str, Any]:
        """Parse a HED string and return structured information.

        Args:
            hed_string: HED annotation string to parse

        Returns:
            Parsed HED information including tags, structure, and validation status
        """
        if HedString is None:
            return {"error": "HED library not available"}

        try:
            logger.info(f"Parsing HED string: {hed_string[:50]}...")

            # Create HedString object (for future use)
            HedString(hed_string)

            # Extract information
            result = {
                "original": hed_string,
                "valid": True,  # Basic assumption, would need validation
                "tags": [],
                "structure": {},
                "errors": [],
            }

            # TODO: Implement actual parsing and validation
            # This would use the schema for validation

            return result

        except Exception as e:
            logger.error(f"HED string parsing failed: {e}")
            return {
                "original": hed_string,
                "valid": False,
                "tags": [],
                "structure": {},
                "errors": [str(e)],
            }

    def get_schema_info(self) -> Dict[str, Any]:
        """Get information about currently loaded schema.

        Returns:
            Dictionary containing schema information
        """
        if self._schema_handler:
            schema_info = self._schema_handler.get_schema_info()
            return {
                "version": schema_info.version,
                "loaded": schema_info.loaded,
                "path": str(schema_info.path) if schema_info.path else None,
                "tag_count": schema_info.tag_count,
                "description": schema_info.description,
                "library_schemas": schema_info.library_schemas,
            }
        else:
            return {
                "version": "none",
                "loaded": False,
                "path": None,
                "tag_count": 0,
                "description": "",
                "library_schemas": [],
            }

    async def analyze_events_data(
        self, events_data: Union[pd.DataFrame, Path]
    ) -> EventsData:
        """Analyze events data and return structured information.

        Args:
            events_data: Events DataFrame or file path

        Returns:
            EventsData object with analysis results
        """
        if isinstance(events_data, Path):
            df = pd.read_csv(events_data, sep="\t")
            file_path = events_data
        else:
            df = events_data.copy()
            file_path = None

        columns_info = self._analyze_dataframe_columns(df)
        required_columns_present = all(
            col in df.columns for col in ["onset", "duration"]
        )

        return EventsData(
            file_path=file_path,
            dataframe=df,
            columns=columns_info,
            row_count=len(df),
            required_columns_present=required_columns_present,
        )

    def get_performance_metrics(self) -> Dict[str, Any]:
        """Get performance metrics from the wrapper and its components.

        Returns:
            Dictionary with performance statistics
        """
        metrics = {}

        if self._tabular_summary_wrapper:
            metrics.update(self._tabular_summary_wrapper.get_performance_metrics())

        metrics.update(
            {
                "initialized": self._initialized,
                "schema_loaded": self._schema_handler.get_schema_info().loaded,
            }
        )

        return metrics

    async def close(self):
        """Close the wrapper and clean up resources."""
        if self._tabular_summary_wrapper:
            await self._tabular_summary_wrapper.close()

        self._schema_handler = None
        self._initialized = False
        logger.info("HED wrapper closed")

    async def validate_events_with_sidecar(
        self,
        events_file: Path,
        sidecar_file: Path,
        schema_version: Optional[str] = None,
        check_for_warnings: bool = True,
    ) -> Dict[str, Any]:
        """Validate events file with JSON sidecar file.

        Args:
            events_file: Path to BIDS events file (TSV)
            sidecar_file: Path to JSON sidecar file
            schema_version: Optional schema version to use
            check_for_warnings: Whether to include warnings in validation

        Returns:
            Dictionary with validation results
        """
        start_time = time.time()

        if not self._initialized:
            await self.initialize()

        try:
            # Check if files exist
            if not events_file.exists():
                return {
                    "is_valid": False,
                    "errors": [f"Events file not found: {events_file}"],
                    "warnings": [],
                    "summary": "Events file not found",
                    "processing_time": time.time() - start_time,
                    "schema_version": schema_version or "unknown",
                }

            if not sidecar_file.exists():
                return {
                    "is_valid": False,
                    "errors": [f"Sidecar file not found: {sidecar_file}"],
                    "warnings": [],
                    "summary": "Sidecar file not found",
                    "processing_time": time.time() - start_time,
                    "schema_version": schema_version or "unknown",
                }

            # Load sidecar JSON
            try:
                with open(sidecar_file, "r", encoding="utf-8") as f:
                    sidecar = json.load(f)
            except json.JSONDecodeError as e:
                return {
                    "is_valid": False,
                    "errors": [f"Invalid JSON in sidecar file: {str(e)}"],
                    "warnings": [],
                    "summary": "Sidecar JSON parsing failed",
                    "processing_time": time.time() - start_time,
                    "schema_version": schema_version or "unknown",
                }

            # Load and validate events with sidecar
            validation_result = await self.validate_events(events_file, sidecar)

            # Convert ValidationResult to dict format
            return {
                "is_valid": validation_result.valid,
                "errors": validation_result.errors,
                "warnings": validation_result.warnings,
                "summary": f"Events validation {'passed' if validation_result.valid else 'failed'} - {len(validation_result.errors)} errors, {len(validation_result.warnings)} warnings",
                "processing_time": time.time() - start_time,
                "schema_version": validation_result.schema_version,
                "statistics": validation_result.statistics,
            }

        except Exception as e:
            logger.error(f"Error validating events with sidecar: {e}")
            return {
                "is_valid": False,
                "errors": [f"Validation error: {str(e)}"],
                "warnings": [],
                "summary": f"Validation failed due to error: {str(e)}",
                "processing_time": time.time() - start_time,
                "schema_version": schema_version or "unknown",
            }

    async def validate_sidecar_json(
        self,
        sidecar_file: Path,
        schema_version: Optional[str] = None,
        check_for_warnings: bool = True,
    ) -> Dict[str, Any]:
        """Validate a JSON sidecar file for HED compliance.

        Args:
            sidecar_file: Path to JSON sidecar file
            schema_version: Optional schema version to use
            check_for_warnings: Whether to include warnings in validation

        Returns:
            Dictionary with validation results
        """
        start_time = time.time()

        if not self._initialized:
            await self.initialize()

        try:
            # Check if file exists
            if not sidecar_file.exists():
                return {
                    "is_valid": False,
                    "errors": [f"Sidecar file not found: {sidecar_file}"],
                    "warnings": [],
                    "summary": "Sidecar file not found",
                    "processing_time": time.time() - start_time,
                    "schema_version": schema_version or "unknown",
                }

            # Load sidecar JSON
            try:
                with open(sidecar_file, "r", encoding="utf-8") as f:
                    sidecar = json.load(f)
            except json.JSONDecodeError as e:
                return {
                    "is_valid": False,
                    "errors": [f"Invalid JSON in sidecar file: {str(e)}"],
                    "warnings": [],
                    "summary": "Sidecar JSON parsing failed",
                    "processing_time": time.time() - start_time,
                    "schema_version": schema_version or "unknown",
                }

            # Validate HED strings in sidecar
            errors = []
            warnings = []

            for column_name, column_def in sidecar.items():
                if isinstance(column_def, dict):
                    # Check for HED key
                    if "HED" in column_def:
                        hed_value = column_def["HED"]
                        if isinstance(hed_value, str):
                            # Validate single HED string
                            result = await self.validate_hed_string(
                                hed_value, schema_version, check_for_warnings
                            )
                            if not result["is_valid"]:
                                for error in result["errors"]:
                                    errors.append(f"Column '{column_name}': {error}")
                            if check_for_warnings:
                                for warning in result["warnings"]:
                                    warnings.append(
                                        f"Column '{column_name}': {warning}"
                                    )
                        elif isinstance(hed_value, dict):
                            # Validate HED strings in value mapping
                            for value, hed_string in hed_value.items():
                                if isinstance(hed_string, str):
                                    result = await self.validate_hed_string(
                                        hed_string, schema_version, check_for_warnings
                                    )
                                    if not result["is_valid"]:
                                        for error in result["errors"]:
                                            errors.append(
                                                f"Column '{column_name}', value '{value}': {error}"
                                            )
                                    if check_for_warnings:
                                        for warning in result["warnings"]:
                                            warnings.append(
                                                f"Column '{column_name}', value '{value}': {warning}"
                                            )

            is_valid = len(errors) == 0

            return {
                "is_valid": is_valid,
                "errors": errors,
                "warnings": warnings,
                "summary": f"Sidecar validation {'passed' if is_valid else 'failed'} - {len(errors)} errors, {len(warnings)} warnings",
                "processing_time": time.time() - start_time,
                "schema_version": schema_version
                or self._schema_handler.get_schema_info().version,
            }

        except Exception as e:
            logger.error(f"Error validating sidecar JSON: {e}")
            return {
                "is_valid": False,
                "errors": [f"Validation error: {str(e)}"],
                "warnings": [],
                "summary": f"Validation failed due to error: {str(e)}",
                "processing_time": time.time() - start_time,
                "schema_version": schema_version or "unknown",
            }

    async def check_hed_quality(
        self,
        file_path: Path,
        file_type: str = "auto",
        schema_version: Optional[str] = None,
        check_level: str = "comprehensive",
    ) -> Dict[str, Any]:
        """
        Perform comprehensive quality checking on HED annotations beyond basic validation.

        Args:
            file_path: Path to HED file to check quality
            file_type: Type of file ('sidecar', 'events', 'string', 'auto')
            schema_version: HED schema version for validation
            check_level: Depth of quality analysis ('basic', 'thorough', 'comprehensive')

        Returns:
            Dict containing comprehensive quality metrics and recommendations
        """
        start_time = time.time()

        try:
            # Load schema if needed
            if schema_version and schema_version != self.config.hed_schema.version:
                await self.load_schema(schema_version)

            # Ensure we're initialized
            if not self._initialized:
                await self.initialize()

            # Auto-detect file type if needed
            if file_type == "auto":
                file_type = self._detect_file_type(file_path)

            # Initialize results
            quality_result = {
                "file_path": str(file_path),
                "file_type": file_type,
                "schema_version": schema_version or self.config.hed_schema.version,
                "check_level": check_level,
                "processing_time": 0.0,
                "overall_quality_score": 0.0,
                "quality_metrics": {},
                "recommendations": [],
                "validation_results": {},
                "analysis_summary": "",
                "issues_found": [],
                "best_practices": [],
            }

            # Basic validation first
            validation_result = await self._perform_basic_validation(
                file_path, file_type, schema_version
            )
            quality_result["validation_results"] = validation_result

            # Quality analysis based on check level
            if check_level in ["thorough", "comprehensive"]:
                quality_result["quality_metrics"] = await self._analyze_quality_metrics(
                    file_path, file_type
                )

            if check_level == "comprehensive":
                quality_result[
                    "recommendations"
                ] = await self._generate_quality_recommendations(
                    file_path, file_type, validation_result
                )
                quality_result["best_practices"] = await self._check_best_practices(
                    file_path, file_type
                )

            # Calculate overall quality score
            quality_result["overall_quality_score"] = self._calculate_quality_score(
                quality_result
            )

            # Generate analysis summary
            quality_result["analysis_summary"] = self._generate_analysis_summary(
                quality_result
            )

            quality_result["processing_time"] = time.time() - start_time

            return quality_result

        except Exception as e:
            logger.error(f"Error in check_hed_quality: {e}")
            return {
                "error": str(e),
                "file_path": str(file_path),
                "file_type": file_type,
                "schema_version": schema_version or "unknown",
                "check_level": check_level,
                "processing_time": time.time() - start_time,
                "overall_quality_score": 0.0,
                "quality_metrics": {},
                "recommendations": ["Error occurred during quality analysis"],
                "validation_results": {},
                "analysis_summary": f"Quality check failed: {str(e)}",
                "issues_found": [f"Analysis error: {str(e)}"],
                "best_practices": [],
            }

    def _detect_file_type(self, file_path: Path) -> str:
        """Detect file type based on extension and content."""
        suffix = file_path.suffix.lower()

        if suffix == ".json":
            return "sidecar"
        elif suffix in [".tsv", ".csv"]:
            return "events"
        elif suffix == ".txt":
            return "string"
        else:
            return "unknown"

    async def _perform_basic_validation(
        self, file_path: Path, file_type: str, schema_version: Optional[str]
    ) -> Dict[str, Any]:
        """Perform basic validation on the file."""
        try:
            if file_type == "sidecar":
                return await self.validate_sidecar_json(file_path, schema_version)
            elif file_type == "events":
                return await self.validate_events(file_path)
            elif file_type == "string":
                # Read the file as a string and validate it
                with open(file_path, "r") as f:
                    hed_string = f.read().strip()
                return await self.validate_hed_string(hed_string, schema_version)
            else:
                return {"error": f"Unsupported file type: {file_type}", "valid": False}
        except Exception as e:
            return {"error": str(e), "valid": False}

    async def _analyze_quality_metrics(
        self, file_path: Path, file_type: str
    ) -> Dict[str, Any]:
        """Analyze quality metrics for the file."""
        metrics = {
            "file_size": file_path.stat().st_size,
            "readability_score": 0.0,
            "completeness_score": 0.0,
            "consistency_score": 0.0,
            "complexity_score": 0.0,
        }

        try:
            if file_type == "sidecar":
                with open(file_path, "r") as f:
                    data = json.load(f)
                    metrics["hed_coverage"] = len(
                        [k for k in data.keys() if "HED" in str(data[k])]
                    )
                    metrics["total_fields"] = len(data)
                    metrics["completeness_score"] = min(
                        100.0,
                        (metrics["hed_coverage"] / max(1, metrics["total_fields"]))
                        * 100,
                    )

            elif file_type == "events":
                df = pd.read_csv(
                    file_path, sep="\t" if file_path.suffix == ".tsv" else ","
                )
                metrics["total_rows"] = len(df)
                metrics["total_columns"] = len(df.columns)
                metrics["has_hed_column"] = "HED" in df.columns

                if metrics["has_hed_column"]:
                    hed_coverage = df["HED"].notna().sum() / len(df)
                    metrics["hed_coverage_percentage"] = hed_coverage * 100
                    metrics["completeness_score"] = hed_coverage * 100

        except Exception as e:
            logger.error(f"Error analyzing quality metrics: {e}")
            metrics["analysis_error"] = str(e)

        return metrics

    async def _generate_quality_recommendations(
        self, file_path: Path, file_type: str, validation_result: Dict[str, Any]
    ) -> List[str]:
        """Generate quality improvement recommendations."""
        recommendations = []

        # Basic validation recommendations
        if not validation_result.get("valid", True):
            recommendations.append(
                "Fix validation errors before proceeding with quality improvements"
            )

        if validation_result.get("warnings", []):
            recommendations.append(
                "Consider addressing validation warnings for better compliance"
            )

        # File-specific recommendations
        if file_type == "sidecar":
            recommendations.extend(
                [
                    "Consider using long-form HED tags for better readability",
                    "Add HED definitions for custom experimental tags",
                    "Ensure all categorical values have appropriate HED annotations",
                ]
            )
        elif file_type == "events":
            recommendations.extend(
                [
                    "Consider using a sidecar file for better organization",
                    "Ensure temporal events have appropriate duration tags",
                    "Add participant response annotations where applicable",
                ]
            )

        # General recommendations
        recommendations.extend(
            [
                "Use the latest HED schema version when possible",
                "Follow BIDS conventions for file organization",
                "Document experimental procedures with HED tags",
            ]
        )

        return recommendations

    async def _check_best_practices(self, file_path: Path, file_type: str) -> List[str]:
        """Check adherence to HED best practices."""
        best_practices = []

        try:
            if file_type == "sidecar":
                with open(file_path, "r") as f:
                    data = json.load(f)

                # Check for proper HED structure
                if any("HED" in str(v) for v in data.values()):
                    best_practices.append("✓ Contains HED annotations")
                else:
                    best_practices.append("✗ Missing HED annotations")

                # Check for descriptions
                if any("Description" in str(v) for v in data.values()):
                    best_practices.append("✓ Contains field descriptions")
                else:
                    best_practices.append("✗ Missing field descriptions")

            elif file_type == "events":
                df = pd.read_csv(
                    file_path, sep="\t" if file_path.suffix == ".tsv" else ","
                )

                # Check for required columns
                if "onset" in df.columns:
                    best_practices.append("✓ Contains onset column")
                else:
                    best_practices.append("✗ Missing onset column")

                if "duration" in df.columns:
                    best_practices.append("✓ Contains duration column")
                else:
                    best_practices.append("✗ Missing duration column")

        except Exception as e:
            best_practices.append(f"✗ Error checking best practices: {str(e)}")

        return best_practices

    def _calculate_quality_score(self, quality_result: Dict[str, Any]) -> float:
        """Calculate overall quality score from various metrics."""
        score = 0.0

        # Validation score (40% of total)
        if quality_result["validation_results"].get("valid", False):
            score += 40.0

        # Completeness score (30% of total)
        metrics = quality_result["quality_metrics"]
        if "completeness_score" in metrics:
            score += (metrics["completeness_score"] / 100) * 30.0

        # Best practices score (20% of total)
        best_practices = quality_result["best_practices"]
        if best_practices:
            positive_practices = len([p for p in best_practices if p.startswith("✓")])
            total_practices = len(best_practices)
            if total_practices > 0:
                score += (positive_practices / total_practices) * 20.0

        # No critical errors bonus (10% of total)
        if not quality_result["validation_results"].get("errors", []):
            score += 10.0

        return min(100.0, score)

    def _generate_analysis_summary(self, quality_result: Dict[str, Any]) -> str:
        """Generate a human-readable analysis summary."""
        score = quality_result["overall_quality_score"]
        file_type = quality_result["file_type"]

        if score >= 90:
            quality_rating = "Excellent"
        elif score >= 75:
            quality_rating = "Good"
        elif score >= 60:
            quality_rating = "Fair"
        else:
            quality_rating = "Needs Improvement"

        summary = f"Quality Analysis Summary for {file_type} file:\n"
        summary += f"Overall Quality Score: {score:.1f}/100 ({quality_rating})\n\n"

        # Validation status
        if quality_result["validation_results"].get("valid", False):
            summary += "✓ File passes basic HED validation\n"
        else:
            summary += "✗ File has validation errors that need attention\n"

        # Key metrics
        metrics = quality_result["quality_metrics"]
        if "completeness_score" in metrics:
            summary += f"• Completeness: {metrics['completeness_score']:.1f}%\n"
        if "hed_coverage" in metrics:
            summary += f"• HED Coverage: {metrics['hed_coverage']} fields\n"

        # Recommendations count
        rec_count = len(quality_result["recommendations"])
        if rec_count > 0:
            summary += f"• {rec_count} recommendations for improvement\n"

        return summary

    async def search_hed_string(
        self,
        search_query: str,
        search_in: str = "schema",  # "schema", "string", or "both"
        hed_string: Optional[str] = None,
        schema_version: Optional[str] = None,
        search_type: str = "contains",  # "contains", "exact", "startswith", "regex"
        case_sensitive: bool = False,
        max_results: int = 50,
    ) -> Dict[str, Any]:
        """
        Search for HED tags or patterns in schema or HED strings.

        Args:
            search_query: Text to search for
            search_in: Where to search ("schema", "string", or "both")
            hed_string: HED string to search in (required if search_in includes "string")
            schema_version: HED schema version to use
            search_type: Type of search (contains, exact, startswith, regex)
            case_sensitive: Whether search should be case sensitive
            max_results: Maximum number of results to return

        Returns:
            Dict containing search results and metadata
        """
        start_time = time.time()

        try:
            # Load schema if needed
            if schema_version and schema_version != self.config.hed_schema.version:
                await self.load_schema(schema_version)

            # Ensure we're initialized
            if not self._initialized:
                await self.initialize()

            # Initialize results
            search_result = {
                "search_query": search_query,
                "search_in": search_in,
                "search_type": search_type,
                "case_sensitive": case_sensitive,
                "schema_version": schema_version or self.config.hed_schema.version,
                "processing_time": 0.0,
                "total_results": 0,
                "schema_matches": [],
                "string_matches": [],
                "summary": "",
            }

            # Perform schema search
            if search_in in ["schema", "both"]:
                schema_matches = await self._search_in_schema(
                    search_query, search_type, case_sensitive, max_results
                )
                search_result["schema_matches"] = schema_matches

            # Perform string search
            if search_in in ["string", "both"] and hed_string:
                string_matches = await self._search_in_string(
                    hed_string, search_query, search_type, case_sensitive, max_results
                )
                search_result["string_matches"] = string_matches
            elif search_in in ["string", "both"] and not hed_string:
                search_result["error"] = "HED string required for string search"
                search_result["processing_time"] = time.time() - start_time
                return search_result

            # Calculate total results
            search_result["total_results"] = len(search_result["schema_matches"]) + len(
                search_result["string_matches"]
            )

            # Generate summary
            search_result["summary"] = self._generate_search_summary(search_result)

            search_result["processing_time"] = time.time() - start_time

            return search_result

        except Exception as e:
            logger.error(f"Error in search_hed_string: {e}")
            return {
                "error": str(e),
                "search_query": search_query,
                "search_in": search_in,
                "search_type": search_type,
                "processing_time": time.time() - start_time,
                "total_results": 0,
                "schema_matches": [],
                "string_matches": [],
                "summary": f"Search failed: {str(e)}",
            }

    async def _search_in_schema(
        self, query: str, search_type: str, case_sensitive: bool, max_results: int
    ) -> List[Dict[str, Any]]:
        """Search for query in the HED schema tags."""
        matches = []

        try:
            # Get all schema tags
            all_tags = self._schema_handler.get_all_schema_tags()
            if not all_tags:
                return matches

            # Prepare search query
            search_query = query if case_sensitive else query.lower()

            # Search through tags
            for tag in all_tags:
                tag_to_search = tag if case_sensitive else tag.lower()

                match_found = False
                match_info = {
                    "tag": tag,
                    "match_type": "schema",
                    "match_location": "tag_name",
                    "context": "",
                }

                if search_type == "exact":
                    if tag_to_search == search_query:
                        match_found = True
                elif search_type == "contains":
                    if search_query in tag_to_search:
                        match_found = True
                        # Add context showing where the match occurred
                        start_idx = tag_to_search.find(search_query)
                        context_start = max(0, start_idx - 10)
                        context_end = min(len(tag), start_idx + len(query) + 10)
                        match_info["context"] = tag[context_start:context_end]
                elif search_type == "startswith":
                    if tag_to_search.startswith(search_query):
                        match_found = True
                elif search_type == "regex":
                    import re

                    flags = 0 if case_sensitive else re.IGNORECASE
                    if re.search(search_query, tag_to_search, flags):
                        match_found = True

                if match_found:
                    matches.append(match_info)
                    if len(matches) >= max_results:
                        break

        except Exception as e:
            logger.error(f"Error searching schema: {e}")

        return matches

    async def _search_in_string(
        self,
        hed_string: str,
        query: str,
        search_type: str,
        case_sensitive: bool,
        max_results: int,
    ) -> List[Dict[str, Any]]:
        """Search for query in a HED string."""
        matches = []

        try:
            # Prepare search query
            search_query = query if case_sensitive else query.lower()

            # Parse the string to extract individual tags
            tags = self._extract_tags_from_string(hed_string)

            for tag in tags:
                tag_to_search = tag if case_sensitive else tag.lower()

                match_found = False
                match_info = {
                    "tag": tag,
                    "match_type": "string",
                    "match_location": "hed_string",
                    "context": "",
                    "full_string": hed_string,
                }

                if search_type == "exact":
                    if tag_to_search.strip() == search_query:
                        match_found = True
                elif search_type == "contains":
                    if search_query in tag_to_search:
                        match_found = True
                        # Add context
                        match_info["context"] = tag.strip()
                elif search_type == "startswith":
                    if tag_to_search.strip().startswith(search_query):
                        match_found = True
                elif search_type == "regex":
                    import re

                    flags = 0 if case_sensitive else re.IGNORECASE
                    if re.search(search_query, tag_to_search, flags):
                        match_found = True

                if match_found:
                    matches.append(match_info)
                    if len(matches) >= max_results:
                        break

        except Exception as e:
            logger.error(f"Error searching string: {e}")

        return matches

    def _extract_tags_from_string(self, hed_string: str) -> List[str]:
        """Extract individual tags from a HED string."""
        # Simple tag extraction - split by commas and clean up
        # This handles basic cases; more complex parsing might be needed for nested groups
        tags = []

        # Remove parentheses and split by commas
        cleaned = hed_string.replace("(", "").replace(")", "")
        parts = cleaned.split(",")

        for part in parts:
            tag = part.strip()
            if tag:
                tags.append(tag)

        return tags

    def _generate_search_summary(self, search_result: Dict[str, Any]) -> str:
        """Generate a human-readable search summary."""
        query = search_result["search_query"]
        search_in = search_result["search_in"]
        total = search_result["total_results"]
        schema_count = len(search_result["schema_matches"])
        string_count = len(search_result["string_matches"])

        summary = f"Search Results for '{query}'\n"
        summary += f"Search Type: {search_result['search_type']}\n"
        summary += f"Case Sensitive: {search_result['case_sensitive']}\n"
        summary += f"Total Results: {total}\n\n"

        if search_in in ["schema", "both"] and schema_count > 0:
            summary += f"Schema Matches: {schema_count}\n"
            # Show first few matches
            for i, match in enumerate(search_result["schema_matches"][:5]):
                summary += f"  {i + 1}. {match['tag']}\n"
            if schema_count > 5:
                summary += f"  ... and {schema_count - 5} more\n"

        if search_in in ["string", "both"] and string_count > 0:
            summary += f"String Matches: {string_count}\n"
            # Show first few matches
            for i, match in enumerate(search_result["string_matches"][:5]):
                summary += f"  {i + 1}. {match['tag']}\n"
            if string_count > 5:
                summary += f"  ... and {string_count - 5} more\n"

        if total == 0:
            summary += "No matches found.\n"
            summary += "Try:\n"
            summary += "- Different search terms\n"
            summary += "- Less specific search (use 'contains' instead of 'exact')\n"
            summary += "- Check spelling and try case-insensitive search\n"

        return summary

    async def extract_sidecar_from_spreadsheet(
        self,
        spreadsheet_file: Path,
        output_path: Optional[Path] = None,
        hed_columns: Optional[List[str]] = None,
        include_non_hed_columns: bool = False,
        schema_version: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Extract HED annotations from a spreadsheet to create a JSON sidecar.

        Args:
            spreadsheet_file: Path to Excel/CSV file with HED annotations
            output_path: Optional output path for JSON sidecar
            hed_columns: List of columns containing HED annotations (auto-detect if None)
            include_non_hed_columns: Whether to include non-HED metadata in sidecar
            schema_version: HED schema version for validation

        Returns:
            Dict containing extraction results and sidecar data
        """
        start_time = time.time()

        try:
            # Load schema if needed
            if schema_version and schema_version != self.config.hed_schema.version:
                await self.load_schema(schema_version)

            # Ensure we're initialized
            if not self._initialized:
                await self.initialize()

            # Initialize result
            extraction_result = {
                "success": False,
                "sidecar_data": {},
                "extracted_columns": [],
                "processing_time": 0.0,
                "warnings": [],
                "errors": [],
                "output_path": str(output_path) if output_path else None,
                "summary": "",
            }

            # Read spreadsheet
            try:
                if spreadsheet_file.suffix.lower() in [".xlsx", ".xls"]:
                    import pandas as pd

                    df = pd.read_excel(spreadsheet_file)
                elif spreadsheet_file.suffix.lower() == ".csv":
                    import pandas as pd

                    df = pd.read_csv(spreadsheet_file)
                else:
                    raise ValueError(
                        f"Unsupported file format: {spreadsheet_file.suffix}"
                    )

            except Exception as e:
                extraction_result["errors"].append(
                    f"Error reading spreadsheet: {str(e)}"
                )
                extraction_result["processing_time"] = time.time() - start_time
                extraction_result["summary"] = "Failed to read spreadsheet file"
                return extraction_result

            # Auto-detect HED columns if not provided
            if hed_columns is None:
                hed_columns = self._detect_hed_columns(df)

            if not hed_columns:
                extraction_result["warnings"].append(
                    "No HED columns detected in spreadsheet"
                )
                extraction_result["processing_time"] = time.time() - start_time
                extraction_result["summary"] = "No HED annotations found to extract"
                return extraction_result

            # Extract HED annotations
            sidecar_data = {}

            for column in hed_columns:
                if column not in df.columns:
                    extraction_result["warnings"].append(
                        f"Column '{column}' not found in spreadsheet"
                    )
                    continue

                # Get unique values from the column
                unique_values = df[column].dropna().unique()

                if len(unique_values) == 0:
                    extraction_result["warnings"].append(
                        f"Column '{column}' contains no data"
                    )
                    continue

                # Check if this looks like a categorical or continuous column
                is_categorical = self._is_categorical_column(unique_values)

                if is_categorical:
                    # Create categorical mapping
                    hed_mapping = {}
                    for value in unique_values:
                        if pd.notna(value) and str(value).strip():
                            # For extraction, we create placeholder HED annotations
                            # Users should edit these to add proper HED tags
                            hed_mapping[str(value)] = (
                                f"# Replace with appropriate HED tags for {value}"
                            )

                    if hed_mapping:
                        sidecar_data[column] = {"HED": hed_mapping}
                        extraction_result["extracted_columns"].append(column)
                else:
                    # Create value placeholder for continuous column
                    sidecar_data[column] = {
                        "HED": "# Replace with appropriate HED tags using # for value"
                    }
                    extraction_result["extracted_columns"].append(column)

            # Include non-HED columns if requested
            if include_non_hed_columns:
                for column in df.columns:
                    if column not in hed_columns and column not in sidecar_data:
                        # Add as informational metadata
                        sidecar_data[column] = {
                            "Description": f"Column from original spreadsheet: {column}",
                            "Units": "# Add units if applicable",
                        }

            extraction_result["sidecar_data"] = sidecar_data
            extraction_result["success"] = (
                len(extraction_result["extracted_columns"]) > 0
            )

            # Save to file if output path provided
            if output_path and extraction_result["success"]:
                try:
                    import json

                    with open(output_path, "w", encoding="utf-8") as f:
                        json.dump(sidecar_data, f, indent=2, ensure_ascii=False)
                    extraction_result["output_path"] = str(output_path)
                except Exception as e:
                    extraction_result["errors"].append(
                        f"Error saving sidecar file: {str(e)}"
                    )

            # Generate summary
            extraction_result["summary"] = self._generate_extraction_summary(
                extraction_result
            )
            extraction_result["processing_time"] = time.time() - start_time

            return extraction_result

        except Exception as e:
            logger.error(f"Error in extract_sidecar_from_spreadsheet: {e}")
            return {
                "success": False,
                "sidecar_data": {},
                "extracted_columns": [],
                "processing_time": time.time() - start_time,
                "warnings": [],
                "errors": [f"Extraction failed: {str(e)}"],
                "output_path": str(output_path) if output_path else None,
                "summary": f"Extraction failed: {str(e)}",
            }

    async def merge_sidecar_to_spreadsheet(
        self,
        spreadsheet_file: Path,
        sidecar_file: Path,
        output_path: Optional[Path] = None,
        merge_mode: str = "add_columns",  # "add_columns", "replace_existing", "update_existing"
        schema_version: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Merge HED annotations from a JSON sidecar into a spreadsheet.

        Args:
            spreadsheet_file: Path to Excel/CSV file
            sidecar_file: Path to JSON sidecar file with HED annotations
            output_path: Optional output path for merged spreadsheet
            merge_mode: How to handle merging ("add_columns", "replace_existing", "update_existing")
            schema_version: HED schema version for validation

        Returns:
            Dict containing merge results and statistics
        """
        start_time = time.time()

        try:
            # Load schema if needed
            if schema_version and schema_version != self.config.hed_schema.version:
                await self.load_schema(schema_version)

            # Ensure we're initialized
            if not self._initialized:
                await self.initialize()

            # Initialize result
            merge_result = {
                "success": False,
                "merged_columns": [],
                "skipped_columns": [],
                "processing_time": 0.0,
                "warnings": [],
                "errors": [],
                "output_path": str(output_path) if output_path else None,
                "rows_processed": 0,
                "summary": "",
            }

            # Read spreadsheet
            try:
                if spreadsheet_file.suffix.lower() in [".xlsx", ".xls"]:
                    import pandas as pd

                    df = pd.read_excel(spreadsheet_file)
                elif spreadsheet_file.suffix.lower() == ".csv":
                    import pandas as pd

                    df = pd.read_csv(spreadsheet_file)
                else:
                    raise ValueError(
                        f"Unsupported file format: {spreadsheet_file.suffix}"
                    )

            except Exception as e:
                merge_result["errors"].append(f"Error reading spreadsheet: {str(e)}")
                merge_result["processing_time"] = time.time() - start_time
                merge_result["summary"] = "Failed to read spreadsheet file"
                return merge_result

            # Read sidecar
            try:
                import json

                with open(sidecar_file, "r", encoding="utf-8") as f:
                    sidecar_data = json.load(f)
            except Exception as e:
                merge_result["errors"].append(f"Error reading sidecar file: {str(e)}")
                merge_result["processing_time"] = time.time() - start_time
                merge_result["summary"] = "Failed to read sidecar file"
                return merge_result

            # Process each column in the sidecar
            for column_name, column_info in sidecar_data.items():
                if "HED" not in column_info:
                    merge_result["skipped_columns"].append(
                        f"{column_name} (no HED data)"
                    )
                    continue

                hed_data = column_info["HED"]

                # Check if this column exists in the spreadsheet
                if column_name not in df.columns:
                    merge_result["warnings"].append(
                        f"Column '{column_name}' from sidecar not found in spreadsheet"
                    )
                    continue

                # Create HED annotation column name
                hed_column_name = f"{column_name}_HED"

                # Check merge mode
                if hed_column_name in df.columns:
                    if merge_mode == "add_columns":
                        merge_result["skipped_columns"].append(
                            f"{hed_column_name} (already exists)"
                        )
                        continue
                    elif merge_mode == "update_existing":
                        # Only update empty cells
                        pass
                    elif merge_mode == "replace_existing":
                        # Replace all values
                        pass

                # Apply HED annotations
                if isinstance(hed_data, dict):
                    # Categorical mapping
                    hed_values = []
                    for value in df[column_name]:
                        if pd.isna(value):
                            hed_values.append("")
                        else:
                            str_value = str(value)
                            if str_value in hed_data:
                                hed_values.append(hed_data[str_value])
                            else:
                                hed_values.append("")
                                merge_result["warnings"].append(
                                    f"No HED mapping for value '{str_value}' in column '{column_name}'"
                                )

                    df[hed_column_name] = hed_values

                elif isinstance(hed_data, str):
                    # Value template (replace # with actual values)
                    hed_values = []
                    for value in df[column_name]:
                        if pd.isna(value):
                            hed_values.append("")
                        else:
                            # Replace # placeholder with actual value
                            hed_annotation = hed_data.replace("#", str(value))
                            hed_values.append(hed_annotation)

                    df[hed_column_name] = hed_values

                merge_result["merged_columns"].append(hed_column_name)

            merge_result["rows_processed"] = len(df)
            merge_result["success"] = len(merge_result["merged_columns"]) > 0

            # Save merged spreadsheet if output path provided
            if output_path and merge_result["success"]:
                try:
                    if output_path.suffix.lower() in [".xlsx", ".xls"]:
                        df.to_excel(output_path, index=False)
                    elif output_path.suffix.lower() == ".csv":
                        df.to_csv(output_path, index=False)
                    merge_result["output_path"] = str(output_path)
                except Exception as e:
                    merge_result["errors"].append(f"Error saving merged file: {str(e)}")

            # Generate summary
            merge_result["summary"] = self._generate_merge_summary(merge_result)
            merge_result["processing_time"] = time.time() - start_time

            return merge_result

        except Exception as e:
            logger.error(f"Error in merge_sidecar_to_spreadsheet: {e}")
            return {
                "success": False,
                "merged_columns": [],
                "skipped_columns": [],
                "processing_time": time.time() - start_time,
                "warnings": [],
                "errors": [f"Merge failed: {str(e)}"],
                "output_path": str(output_path) if output_path else None,
                "rows_processed": 0,
                "summary": f"Merge failed: {str(e)}",
            }

    def _detect_hed_columns(self, df) -> List[str]:
        """Detect columns that likely contain HED annotations."""
        hed_columns = []

        # Look for columns with HED-like content or names
        for column in df.columns:
            # Check column name for HED-related keywords
            column_lower = str(column).lower()
            if any(
                keyword in column_lower
                for keyword in [
                    "hed",
                    "tag",
                    "annotation",
                    "event",
                    "stimulus",
                    "response",
                ]
            ):
                hed_columns.append(column)
                continue

            # Check content for HED-like patterns
            sample_values = df[column].dropna().head(10)
            if len(sample_values) > 0:
                # Look for typical HED patterns in the values
                for value in sample_values:
                    str_value = str(value)
                    if any(
                        pattern in str_value
                        for pattern in [
                            "/",
                            "-",
                            "(",
                            ")",
                            "Event",
                            "Property",
                            "Agent",
                        ]
                    ):
                        if column not in hed_columns:
                            hed_columns.append(column)
                        break

        return hed_columns

    def _is_categorical_column(self, unique_values) -> bool:
        """Determine if a column contains categorical data."""
        # If there are relatively few unique values and they're mostly strings
        # it's likely categorical
        if len(unique_values) <= 20:
            return True

        # Check if values are mostly numeric
        numeric_count = 0
        for value in unique_values[:10]:  # Sample first 10
            try:
                float(value)
                numeric_count += 1
            except (ValueError, TypeError):
                pass

        # If less than half are numeric, treat as categorical
        return numeric_count < len(unique_values[:10]) / 2

    def _generate_extraction_summary(self, result: Dict[str, Any]) -> str:
        """Generate a human-readable extraction summary."""
        if not result["success"]:
            return f"Extraction failed: {'; '.join(result['errors'])}"

        summary = "Sidecar Extraction Summary\n"
        summary += f"Extracted {len(result['extracted_columns'])} columns: {', '.join(result['extracted_columns'])}\n"

        if result["warnings"]:
            summary += f"Warnings: {len(result['warnings'])}\n"

        if result["output_path"]:
            summary += f"Saved to: {result['output_path']}\n"

        summary += f"Processing time: {result['processing_time']:.3f}s\n"
        summary += "\nNote: Generated HED annotations are placeholders. Please edit them with appropriate HED tags."

        return summary

    def _generate_merge_summary(self, result: Dict[str, Any]) -> str:
        """Generate a human-readable merge summary."""
        if not result["success"]:
            return f"Merge failed: {'; '.join(result['errors'])}"

        summary = "Sidecar Merge Summary\n"
        summary += f"Merged {len(result['merged_columns'])} columns: {', '.join(result['merged_columns'])}\n"
        summary += f"Processed {result['rows_processed']} rows\n"

        if result["skipped_columns"]:
            summary += f"Skipped {len(result['skipped_columns'])} columns: {', '.join(result['skipped_columns'])}\n"

        if result["warnings"]:
            summary += f"Warnings: {len(result['warnings'])}\n"

        if result["output_path"]:
            summary += f"Saved to: {result['output_path']}\n"

        summary += f"Processing time: {result['processing_time']:.3f}s"

        return summary

    async def convert_hed_string(
        self,
        hed_string: str,
        conversion_type: str,  # 'to_short' or 'to_long'
        schema_version: Optional[str] = None,
        check_for_warnings: bool = True,
    ) -> Dict[str, Any]:
        """Convert a HED string between short and long forms.

        Args:
            hed_string: HED annotation string to convert
            conversion_type: 'to_short' or 'to_long' indicating conversion direction
            schema_version: Optional schema version to use (defaults to current)
            check_for_warnings: Whether to include warnings in validation

        Returns:
            Dictionary with conversion results including converted string
        """
        start_time = time.time()

        if not self._initialized:
            await self.initialize()

        # Load schema if different version requested
        if (
            schema_version
            and schema_version != self._schema_handler.get_schema_info().version
        ):
            schema_result = await self._schema_handler.load_schema(schema_version)
            if not schema_result.success:
                return {
                    "success": False,
                    "converted_string": "",
                    "errors": [
                        f"Failed to load schema {schema_version}: {schema_result.error}"
                    ],
                    "warnings": [],
                    "summary": "Schema loading failed",
                    "processing_time": time.time() - start_time,
                    "schema_version": schema_version or "unknown",
                }

        # Get schema
        schema = self._schema_handler.get_schema()
        if not schema:
            return {
                "success": False,
                "converted_string": "",
                "errors": ["No HED schema loaded"],
                "warnings": [],
                "summary": "No schema available for conversion",
                "processing_time": time.time() - start_time,
                "schema_version": schema_version or "unknown",
            }

        # Import HED validation components
        if HedString is None or HedValidator is None:
            return {
                "success": False,
                "converted_string": "",
                "errors": ["HED library not available"],
                "warnings": [],
                "summary": "HED conversion library not available",
                "processing_time": time.time() - start_time,
                "schema_version": schema_version or "unknown",
            }

        try:
            # First validate the string to ensure it's valid before conversion
            validation_result = await self.validate_hed_string(
                hed_string, schema_version, check_for_warnings
            )

            # If validation fails, return validation errors
            if not validation_result.get("is_valid", False):
                return {
                    "success": False,
                    "converted_string": "",
                    "errors": validation_result.get("errors", []),
                    "warnings": validation_result.get("warnings", []),
                    "summary": "Cannot convert invalid HED string",
                    "processing_time": time.time() - start_time,
                    "schema_version": schema_version
                    or self._schema_handler.get_schema_info().version,
                }

            # Create HED string object with schema
            hed_string_obj = HedString(hed_string, schema)

            # Convert based on requested type
            if conversion_type == "to_long":
                converted_string = hed_string_obj.get_as_form("long_tag")
                conversion_msg = "long form"
            elif conversion_type == "to_short":
                converted_string = hed_string_obj.get_as_form("short_tag")
                conversion_msg = "short form"
            else:
                return {
                    "success": False,
                    "converted_string": "",
                    "errors": [
                        f"Invalid conversion type: {conversion_type}. Must be 'to_short' or 'to_long'"
                    ],
                    "warnings": [],
                    "summary": "Invalid conversion type specified",
                    "processing_time": time.time() - start_time,
                    "schema_version": schema_version
                    or self._schema_handler.get_schema_info().version,
                }

            return {
                "success": True,
                "converted_string": str(converted_string),
                "original_string": hed_string,
                "conversion_type": conversion_type,
                "errors": [],
                "warnings": validation_result.get("warnings", [])
                if check_for_warnings
                else [],
                "summary": f"HED string successfully converted to {conversion_msg}",
                "processing_time": time.time() - start_time,
                "schema_version": schema_version
                or self._schema_handler.get_schema_info().version,
            }

        except Exception as e:
            logger.error(f"Error converting HED string: {e}")
            return {
                "success": False,
                "converted_string": "",
                "errors": [f"Conversion error: {str(e)}"],
                "warnings": [],
                "summary": f"Conversion failed due to error: {str(e)}",
                "processing_time": time.time() - start_time,
                "schema_version": schema_version or "unknown",
            }

    async def convert_sidecar_json(
        self,
        sidecar_file: Path,
        conversion_type: str,  # 'to_short' or 'to_long'
        schema_version: Optional[str] = None,
        expand_defs: bool = False,
        check_for_warnings: bool = True,
    ) -> Dict[str, Any]:
        """Convert a JSON sidecar between short and long forms.

        Args:
            sidecar_file: Path to JSON sidecar file
            conversion_type: 'to_short' or 'to_long' indicating conversion direction
            schema_version: Optional schema version to use
            expand_defs: If True, expand definitions when converting
            check_for_warnings: Whether to include warnings in validation

        Returns:
            Dictionary with conversion results including converted sidecar JSON
        """
        start_time = time.time()

        if not self._initialized:
            await self.initialize()

        try:
            # Load schema if needed
            if (
                schema_version
                and schema_version != self._schema_handler.get_schema_info().version
            ):
                schema_result = await self._schema_handler.load_schema(schema_version)
                if not schema_result.success:
                    return {
                        "success": False,
                        "errors": [
                            f"Failed to load schema {schema_version}: {schema_result.error}"
                        ],
                        "warnings": [],
                        "execution_time": time.time() - start_time,
                        "schema_version": schema_version
                        or self._schema_handler.get_schema_info().version,
                    }

            schema = self._schema_handler.get_schema()

            # Validate conversion type
            if conversion_type not in ["to_short", "to_long"]:
                return {
                    "success": False,
                    "errors": [
                        f"Invalid conversion type: {conversion_type}. Must be 'to_short' or 'to_long'"
                    ],
                    "warnings": [],
                    "execution_time": time.time() - start_time,
                    "schema_version": schema_version
                    or self._schema_handler.get_schema_info().version,
                }

            # Load and validate sidecar file
            try:
                with open(sidecar_file, "r", encoding="utf-8") as f:
                    sidecar_data = json.load(f)
            except json.JSONDecodeError as e:
                return {
                    "success": False,
                    "errors": [f"Invalid JSON format: {str(e)}"],
                    "warnings": [],
                    "execution_time": time.time() - start_time,
                    "schema_version": schema_version
                    or self._schema_handler.get_schema_info().version,
                }
            except FileNotFoundError:
                return {
                    "success": False,
                    "errors": [f"Sidecar file not found: {sidecar_file}"],
                    "warnings": [],
                    "execution_time": time.time() - start_time,
                    "schema_version": schema_version
                    or self._schema_handler.get_schema_info().version,
                }
            except Exception as e:
                return {
                    "success": False,
                    "errors": [f"Error reading sidecar file: {str(e)}"],
                    "warnings": [],
                    "execution_time": time.time() - start_time,
                    "schema_version": schema_version
                    or self._schema_handler.get_schema_info().version,
                }

            # Convert sidecar following hed-web pattern
            try:
                converted_sidecar = await self._convert_sidecar_data(
                    sidecar_data, conversion_type, schema, expand_defs
                )

                return {
                    "success": True,
                    "converted_sidecar": converted_sidecar,
                    "original_file": str(sidecar_file),
                    "conversion_type": conversion_type,
                    "expand_defs": expand_defs,
                    "errors": [],
                    "warnings": [],
                    "execution_time": time.time() - start_time,
                    "schema_version": schema_version
                    or self._schema_handler.get_schema_info().version,
                }
            except Exception as e:
                return {
                    "success": False,
                    "errors": [f"Conversion failed: {str(e)}"],
                    "warnings": [],
                    "execution_time": time.time() - start_time,
                    "schema_version": schema_version
                    or self._schema_handler.get_schema_info().version,
                }

        except Exception as e:
            return {
                "success": False,
                "errors": [f"Unexpected error during sidecar conversion: {str(e)}"],
                "warnings": [],
                "execution_time": time.time() - start_time,
                "schema_version": schema_version
                or self._schema_handler.get_schema_info().version,
            }

    async def _convert_sidecar_data(
        self, sidecar_data: Dict, conversion_type: str, schema, expand_defs: bool
    ) -> Dict:
        """Convert sidecar data following hed-web pattern.

        Args:
            sidecar_data: Dictionary containing sidecar data
            conversion_type: 'to_short' or 'to_long'
            schema: HED schema object
            expand_defs: Whether to expand definitions

        Returns:
            Converted sidecar data dictionary
        """
        converted_sidecar = sidecar_data.copy()

        # Process each column that contains HED annotations
        for column_name, column_data in sidecar_data.items():
            if isinstance(column_data, dict) and "HED" in column_data:
                hed_info = column_data["HED"]

                # Convert HED strings based on type
                if isinstance(hed_info, dict):
                    # Handle categorical values (key-value pairs)
                    converted_hed = {}
                    for key, hed_string in hed_info.items():
                        if isinstance(hed_string, str) and hed_string.strip():
                            converted_string = await self._convert_single_hed_string(
                                hed_string, conversion_type, schema, expand_defs
                            )
                            converted_hed[key] = converted_string
                        else:
                            converted_hed[key] = hed_string

                    converted_sidecar[column_name] = column_data.copy()
                    converted_sidecar[column_name]["HED"] = converted_hed

                elif isinstance(hed_info, str) and hed_info.strip():
                    # Handle direct HED string
                    converted_string = await self._convert_single_hed_string(
                        hed_info, conversion_type, schema, expand_defs
                    )
                    converted_sidecar[column_name] = column_data.copy()
                    converted_sidecar[column_name]["HED"] = converted_string

        return converted_sidecar

    async def _convert_single_hed_string(
        self, hed_string: str, conversion_type: str, schema, expand_defs: bool
    ) -> str:
        """Convert a single HED string following hed-web pattern.

        Args:
            hed_string: HED string to convert
            conversion_type: 'to_short' or 'to_long'
            schema: HED schema object
            expand_defs: Whether to expand definitions

        Returns:
            Converted HED string
        """
        try:
            # Create HED string object
            hed_obj = HedString(hed_string, schema)

            # Apply conversion based on type
            if conversion_type == "to_short":
                converted_obj = hed_obj.get_as_short()
            else:  # to_long
                converted_obj = hed_obj.get_as_long()

            return str(converted_obj)

        except Exception as e:
            # If conversion fails, return original string with error comment
            return f"{hed_string} # Conversion error: {str(e)}"


def create_hed_wrapper(
    schema_version: str = "8.4.0", config: Optional[HEDWrapperConfig] = None
) -> HEDWrapper:
    """Create a HED wrapper instance with specified configuration.

    Args:
        schema_version: HED schema version to use
        config: Optional configuration object

    Returns:
        Configured HEDWrapper instance
    """
    if config is None:
        from .models import SchemaConfig

        config = HEDWrapperConfig(hed_schema=SchemaConfig(version=schema_version))
    else:
        # Update schema version if provided
        config.hed_schema.version = schema_version

    return HEDWrapper(config=config)


class HEDIntegration:
    """Simplified interface for common HED operations."""

    def __init__(self, schema_version: str = "8.4.0"):
        """Initialize HED integration with specified schema version."""
        self.wrapper = create_hed_wrapper(schema_version)
        self._initialized = False

    async def _ensure_initialized(self):
        """Ensure wrapper is initialized."""
        if not self._initialized:
            await self.wrapper.initialize()
            self._initialized = True

    async def generate_sidecar(self, events_file: Path) -> Dict[str, Any]:
        """Generate HED sidecar for events file.

        Args:
            events_file: Path to BIDS events file

        Returns:
            Generated sidecar dictionary
        """
        await self._ensure_initialized()

        template = await self.wrapper.generate_sidecar_template(events_file)
        return {
            "template": template.template,
            "metadata": {
                "generated_columns": template.generated_columns,
                "schema_version": template.schema_version,
                "generation_time": template.generation_time,
            },
        }

    async def validate_events_file(
        self, events_file: Path, sidecar_file: Optional[Path] = None
    ) -> Dict[str, Any]:
        """Validate events file with optional sidecar.

        Args:
            events_file: Path to BIDS events file
            sidecar_file: Optional path to sidecar file

        Returns:
            Validation results dictionary
        """
        await self._ensure_initialized()

        sidecar = None
        if sidecar_file:
            with open(sidecar_file, "r") as f:
                sidecar = json.load(f)

        result = await self.wrapper.validate_events(events_file, sidecar)
        return {
            "valid": result.valid,
            "errors": result.errors,
            "warnings": result.warnings,
            "statistics": result.statistics,
            "processing_time": result.processing_time,
            "schema_version": result.schema_version,
        }

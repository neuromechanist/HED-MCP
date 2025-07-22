"""Test module for HED tools import functionality.

This module tests that the core functionality of the HED tools package
can be imported correctly after the major code cleanup.
"""

import sys
import pytest


def test_package_import():
    """Test that the main package can be imported."""
    import hed_tools

    assert hasattr(hed_tools, "__version__")
    info = hed_tools.get_package_info()
    assert isinstance(info, dict)
    assert "name" in info
    assert "version" in info


def test_server_main_import():
    """Test that the server main function can be imported."""
    from hed_tools import server_main

    assert callable(server_main)


def test_hedwrapper_import():
    """Test that HEDWrapper can be imported."""
    from hed_tools import HEDWrapper
    from hed_tools.hed_integration.hed_wrapper import HEDWrapper as DirectHEDWrapper

    # Both should be the same class
    assert HEDWrapper is DirectHEDWrapper

    # Test instantiation
    wrapper = HEDWrapper()
    assert hasattr(wrapper, "initialize")
    assert hasattr(wrapper, "validate_hed_string")


def test_core_integration_modules():
    """Test that core hed_integration modules can be imported."""
    from hed_tools.hed_integration.hed_wrapper import HEDWrapper
    from hed_tools.hed_integration.validation import HEDValidator
    from hed_tools.hed_integration.schema import SchemaHandler

    # Test basic instantiation
    wrapper = HEDWrapper()
    assert wrapper is not None

    validator = HEDValidator()
    assert validator is not None

    handler = SchemaHandler()
    assert handler is not None


def test_utils_modules():
    """Test that remaining utils modules can be imported."""
    from hed_tools.utils.security import SecureConfig
    from hed_tools.utils.validation_models import HedStringValidationRequest

    # Test that classes exist and are callable
    assert SecureConfig is not None
    assert HedStringValidationRequest is not None
    assert callable(SecureConfig)
    assert callable(HedStringValidationRequest)


def test_all_modules_importable():
    """Test that all remaining modules in the package are importable."""
    modules_to_test = [
        "hed_tools",
        "hed_tools.server",
        "hed_tools.server.server",
        "hed_tools.hed_integration",
        "hed_tools.hed_integration.hed_wrapper",
        "hed_tools.hed_integration.validation",
        "hed_tools.hed_integration.schema",
        "hed_tools.hed_integration.tabular_summary",
        "hed_tools.hed_integration.models",
        "hed_tools.utils",
        "hed_tools.utils.security",
        "hed_tools.utils.validation_models",
    ]

    for module_name in modules_to_test:
        try:
            __import__(module_name)
        except ImportError as e:
            pytest.fail(f"Failed to import {module_name}: {e}")


if __name__ == "__main__":
    # Run basic tests when executed directly
    print("Running streamlined import tests...")

    try:
        test_package_import()
        print("✅ Package import test passed")

        test_server_main_import()
        print("✅ Server main import test passed")

        test_hedwrapper_import()
        print("✅ HEDWrapper import test passed")

        test_core_integration_modules()
        print("✅ Core integration modules test passed")

        test_utils_modules()
        print("✅ Utils modules test passed")

        test_all_modules_importable()
        print("✅ All modules importable test passed")

        print("\n🎉 All import tests passed successfully!")

    except Exception as e:
        print(f"❌ Test failed: {e}")
        import traceback

        traceback.print_exc()
        sys.exit(1)

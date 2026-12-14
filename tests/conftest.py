"""Collection rules for the test suite.

Some files under tests/ are hand-run diagnostic scripts, not pytest tests:
they run at import time against files on a developer PC (hard-coded
C:/Users/... paths) or exit the interpreter. They stay in the repo for manual
use but are not collected.

Tests that drive the native libiec61850 library are collected only where the
library can be loaded (it is committed for Windows; Linux needs
scripts/build_libiec61850_linux.sh).
"""
collect_ignore = [
    "test_abb_icd.py",          # script: hard-coded local ICD path
    "test_icd_extraction.py",   # script: hard-coded local SCD path
    "test_pyiec61850.py",       # script: calls sys.exit, needs pyiec61850 SWIG module
    "test_iec61850_wrapper.py", # script: needs a 'wrapper' fixture that does not exist
]


def _libiec61850_available() -> bool:
    try:
        from src.protocols.iec61850 import lib61850  # noqa: F401
        return True
    except Exception:
        return False


if not _libiec61850_available():
    collect_ignore += [
        "test_iec61850_sbo_validation.py",
    ]

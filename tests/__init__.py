"""Test suite. Run with python -m unittest from the repository root."""
import sys
import unittest

linux_only = unittest.skipUnless(
    sys.platform.startswith("linux"), "covers Linux-only behavior")

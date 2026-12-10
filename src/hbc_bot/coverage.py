"""Compatibility alias: the code lives in hbc_commander.coverage."""
import sys

from hbc_commander import coverage as _impl

sys.modules[__name__] = _impl

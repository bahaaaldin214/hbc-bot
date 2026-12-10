"""Compatibility alias: the code lives in hbc_commander.lanes."""
import sys

from hbc_commander import lanes as _impl

sys.modules[__name__] = _impl

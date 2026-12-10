"""Compatibility alias: the code lives in hbc_commander.runner."""
import sys

from hbc_commander import runner as _impl

sys.modules[__name__] = _impl

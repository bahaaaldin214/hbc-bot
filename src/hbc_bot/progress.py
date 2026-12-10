"""Compatibility alias: the code lives in hbc_commander.progress."""
import sys

from hbc_commander import progress as _impl

sys.modules[__name__] = _impl

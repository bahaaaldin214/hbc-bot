"""Compatibility alias: the code lives in hbc_commander.registry."""
import sys

from hbc_commander import registry as _impl

sys.modules[__name__] = _impl

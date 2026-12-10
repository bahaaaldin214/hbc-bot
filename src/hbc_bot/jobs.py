"""Compatibility alias: the code lives in hbc_commander.jobs."""
import sys

from hbc_commander import jobs as _impl

sys.modules[__name__] = _impl

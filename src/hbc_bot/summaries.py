"""Compatibility alias: the code lives in hbc_commander.summaries."""
import sys

from hbc_commander import summaries as _impl

sys.modules[__name__] = _impl

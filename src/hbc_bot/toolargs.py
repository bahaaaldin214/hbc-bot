"""Compatibility alias: the code lives in hbc_commander.toolargs.

Still runnable: ``python -m hbc_bot.toolargs install <tools_dir>``.
"""
import sys

from hbc_commander import toolargs as _impl

if __name__ == "__main__":
    raise SystemExit(_impl.main(sys.argv[1:]))
sys.modules[__name__] = _impl

"""Script shim: ``python src/hbc_bot/stage.py ...`` runs hbc_commander.stage."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hbc_commander.stage import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

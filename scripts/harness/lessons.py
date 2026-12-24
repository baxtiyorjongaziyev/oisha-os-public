"""CLI wrapper for src/services/core/lessons_ledger.py."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src.services.core.lessons_ledger import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())

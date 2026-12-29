"""Run the local checkout without installing a package."""

from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from wzry_ai.cli import main

    raise SystemExit(main())

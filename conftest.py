"""Root conftest: put src/ on sys.path (pytest 6.2 ignores ini `pythonpath`)."""
import sys
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

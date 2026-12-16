import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Tests hash personal-data values with a fixed key instead of creating one in data/bronze/.
os.environ.setdefault("SPINDL_PII_SALT", "spindl-tests")

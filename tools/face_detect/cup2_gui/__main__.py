"""Support both repository-root and tools/face_detect module entry points."""
from pathlib import Path
import sys

if __package__ == "cup2_gui":
    # The short entry point starts below the repository's `tools` package.
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from tools.face_detect.cup2_gui.app import main

if __name__ == "__main__":
    main()

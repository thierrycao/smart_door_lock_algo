"""Entry point for direct-script, module and packaged workbench launches."""
from pathlib import Path
import sys

# Direct execution puts this directory, rather than the repository root, on
# sys.path. Resolve from the file so launching also works from another cwd.
# Frozen executables use PyInstaller's bundled import paths instead.
if not __package__ and not getattr(sys, 'frozen', False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.smart_door_lock_algo.gui import main

if __name__ == '__main__':
    main()

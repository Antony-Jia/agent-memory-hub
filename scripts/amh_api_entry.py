import os
import sys

# PyInstaller's onefile runtime extracts bundled data below sys._MEIPASS.
# Point tiktoken at the checked-in o200k encoding snapshot so strict local
# counting does not need a network download on first launch.
if getattr(sys, "frozen", False):
    bundled_cache = os.path.join(getattr(sys, "_MEIPASS", ""), "tiktoken-cache")
    if os.path.isdir(bundled_cache):
        os.environ.setdefault("TIKTOKEN_CACHE_DIR", bundled_cache)

from services.core.api.main import run

if __name__ == "__main__":
    run()

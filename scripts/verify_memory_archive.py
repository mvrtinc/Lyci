"""HTTP regression: imported SQLite archive wins over changed legacy files."""
import asyncio
import os
from pathlib import Path
import sys

from verify_legacy_memory import verify

if __name__ == '__main__':
    asyncio.run(verify(Path(sys.argv[1]).resolve(strict=True), os.environ['LYCI_TEST_DATABASE_URL'], use_archive=True))

"""Verify the canonical write gateway through HTTP with isolated PG/model."""
import asyncio
import os
from pathlib import Path
import sys

from verify_three_layer_memory import verify

if __name__ == '__main__':
    asyncio.run(verify(Path(sys.argv[1]).resolve(strict=True), os.environ['LYCI_TEST_DATABASE_URL'], verify_writes=True))

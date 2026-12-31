"""Where uploaded files are kept.

A file has a random name that is made here. Nothing that a client sends becomes part of a
path, and an address that does not have exactly our form is refused.

Another kind of storage needs the same methods. FFmpeg reads from a path, so it would have
to download the file first.
"""

import asyncio
import logging
import re
import shutil
import tempfile
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from pathlib import Path

from app.video.exceptions import (
    UploadInterruptedError,
    VideoStorageError,
    VideoTooLargeError,
)

logger = logging.getLogger(__name__)

ADDRESS = re.compile(r"local:([0-9a-f]{32})")
# Until an upload is complete and was checked.
UNFINISHED = ".part"
WORK = "work-"

BUFFER_BYTES = 1024 * 1024
# How long to wait for the next piece of an upload.
STALL_SECONDS = 30.0
# Longer than any upload or analysis takes.
LEFTOVER_SECONDS = 24 * 60 * 60


class LocalStorage:
    """A directory on this machine. All workers must see the same one."""

    def __init__(self, root: Path) -> None:
        # FFmpeg and the database must not depend on where the server was started.
        self._root = root.resolve()

    async def receive(self, pieces: AsyncIterator[bytes], max_bytes: int) -> tuple[str, int]:
        """Save an upload under a new address, and return that with the size.

        It counts as unfinished until `keep`. Nothing stays behind if this fails.
        """
        address = f"local:{uuid.uuid4().hex}"
        size = 0
        buffer = bytearray()
        try:
            await asyncio.to_thread(self._prepare)
            with self.unfinished_path(address).open("xb") as file:
                self.unfinished_path(address).chmod(0o600)
                while (piece := await _next(pieces)) is not None:
                    size += len(piece)
                    if size > max_bytes:
                        raise VideoTooLargeError
                    buffer += piece
                    if len(buffer) >= BUFFER_BYTES:
                        await asyncio.to_thread(file.write, bytes(buffer))
                        buffer.clear()
                await asyncio.to_thread(file.write, bytes(buffer))
        except OSError as error:
            await self.delete(address)
            logger.error("Upload not stored", extra={"error": type(error).__name__})
            raise VideoStorageError from None
        except BaseException:
            await self.delete(address)
            raise
        return address, size

    async def keep(self, address: str) -> None:
        try:
            await asyncio.to_thread(
                self.unfinished_path(address).rename, self.path(address)
            )
        except OSError as error:
            logger.error("Upload not kept", extra={"error": type(error).__name__})
            raise VideoStorageError from None

    async def delete(self, address: str) -> None:
        """Raise VideoStorageError if the file may still be there."""
        try:
            for path in (self.path(address), self.unfinished_path(address)):
                await asyncio.to_thread(path.unlink, missing_ok=True)
        except OSError as error:
            logger.error("File not deleted", extra={"error": type(error).__name__})
            raise VideoStorageError("The video could not be deleted.") from None

    def path(self, address: str) -> Path:
        match = ADDRESS.fullmatch(address)
        if match is None:
            raise VideoStorageError
        return self._root / match[1]

    def unfinished_path(self, address: str) -> Path:
        return self.path(address).with_suffix(UNFINISHED)

    @contextmanager
    def work_directory(self) -> Iterator[Path]:
        """For files that are only needed for a moment."""
        self._prepare()
        with tempfile.TemporaryDirectory(prefix=WORK, dir=self._root) as directory:
            yield Path(directory)

    def remove_leftovers(self) -> int:
        """Remove what processes left behind that were killed. Finished files stay."""
        removed = 0
        if not self._root.is_dir():
            return removed
        for path in self._root.iterdir():
            is_ours = path.suffix == UNFINISHED or path.name.startswith(WORK)
            try:
                if not is_ours or path.stat().st_mtime > time.time() - LEFTOVER_SECONDS:
                    continue
                shutil.rmtree(path) if path.is_dir() else path.unlink()
                removed += 1
            except FileNotFoundError:
                continue  # Another worker was faster.
        return removed

    def _prepare(self) -> None:
        self._root.mkdir(mode=0o700, parents=True, exist_ok=True)


async def _next(pieces: AsyncIterator[bytes]) -> bytes | None:
    try:
        async with asyncio.timeout(STALL_SECONDS):
            return await anext(pieces, None)
    except TimeoutError:  # An OSError, which would look like a full disk.
        raise UploadInterruptedError from None

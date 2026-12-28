"""
File cache with TTL and compression.

The cache is an extra: a hosted instance starts empty, and if the folder cannot
be used the server runs without it.
"""

import asyncio
import gzip
import hashlib
import json
import os
import tempfile
import time
import zlib
from pathlib import Path
from typing import Any

from rival_search_mcp.logging.logger import logger

# The most the cache folder may hold. A warm instance serves many requests
# from the same temp folder, and every page read adds to it.
MAX_CACHE_MB = 100

# What reading a damaged or vanished cache file can raise. ValueError covers
# bad JSON and bad text encoding, OSError covers bad gzip headers.
_UNREADABLE_ENTRY = (OSError, EOFError, zlib.error, ValueError)


class CacheConfig:
    """Configuration for caching behavior."""

    def __init__(
        self,
        enabled: bool = True,
        ttl_seconds: int = 3600,  # 1 hour default
        max_size_mb: int = MAX_CACHE_MB,  # of the whole folder
        compression: bool = True,
        file_cache_dir: str | None = None,  # None: a private temp folder
    ):
        self.enabled = enabled
        self.ttl_seconds = ttl_seconds
        self.max_size_mb = max_size_mb
        self.compression = compression
        self.file_cache_dir = file_cache_dir


class CacheEntry:
    """Represents a cached item with metadata."""

    def __init__(self, data: Any, ttl_seconds: int):
        self.data = data
        self.created_at = time.time()
        self.expires_at = self.created_at + ttl_seconds
        self.access_count = 0
        self.last_accessed = self.created_at
        self.size_bytes = len(json.dumps(data))

    def is_expired(self) -> bool:
        """Check if the cache entry has expired."""
        return time.time() > self.expires_at

    def access(self) -> Any:
        """Access the cached data and update metadata."""
        self.access_count += 1
        self.last_accessed = time.time()
        return self.data

    def to_dict(self) -> dict[str, Any]:
        """Serialize cache entry to dictionary."""
        return {
            "data": self.data,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "access_count": self.access_count,
            "last_accessed": self.last_accessed,
            "size_bytes": self.size_bytes,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CacheEntry":
        """Deserialize cache entry from dictionary.

        Raises ValueError if the dictionary is not a cache entry.
        """
        if not isinstance(data, dict) or not {"data", "created_at", "expires_at"} <= data.keys():
            raise ValueError("not a cache entry")
        entry = cls.__new__(cls)
        entry.data = data["data"]
        entry.created_at = data["created_at"]
        entry.expires_at = data["expires_at"]
        entry.access_count = data.get("access_count", 0)
        entry.last_accessed = data.get("last_accessed", data["created_at"])
        entry.size_bytes = data.get("size_bytes", 0)
        return entry


def _private_cache_dir() -> Path:
    """The default cache folder, created for this user only.

    The temp directory is the one place that is writable on every host this
    runs on. A fixed name there can be created first by another local account,
    which could then read or replace cached pages, so the folder is per user
    and is used only if this user owns it and nobody else can open it.

    Raises OSError if no such folder can be had.
    """
    path = Path(tempfile.gettempdir()) / f"rivalsearch-page-cache-{os.getuid()}"
    path.mkdir(mode=0o700, exist_ok=True)
    owner = path.stat()
    if owner.st_uid != os.getuid() or owner.st_mode & 0o077:
        raise PermissionError(f"{path} is not private to this user")
    return path


class FileCacheBackend:
    """File-based cache backend."""

    def __init__(self, config: CacheConfig):
        """Raises OSError if the cache folder cannot be used."""
        self.config = config
        if config.file_cache_dir:
            self.cache_dir = Path(config.file_cache_dir)
            self.cache_dir.mkdir(parents=True, exist_ok=True)
        else:
            self.cache_dir = _private_cache_dir()
        self._stats = {"hits": 0, "misses": 0, "sets": 0, "deletes": 0}

    def _get_cache_path(self, key: str) -> Path:
        """Get the file path for a cache key."""
        # Create a safe filename from the key
        safe_key = hashlib.md5(key.encode(), usedforsecurity=False).hexdigest()
        return self.cache_dir / f"{safe_key}.cache"

    def _read_entry(self, path: Path) -> CacheEntry:
        data = path.read_bytes()
        if self.config.compression:
            data = gzip.decompress(data)
        return CacheEntry.from_dict(json.loads(data.decode("utf-8")))

    async def get(self, key: str) -> Any | None:
        """Get a value from file cache."""
        cache_path = self._get_cache_path(key)

        try:
            if not cache_path.exists():
                self._stats["misses"] += 1
                return None

            entry = self._read_entry(cache_path)
            if entry.is_expired():
                await self.delete(key)
                self._stats["misses"] += 1
                return None

        except _UNREADABLE_ENTRY as e:
            logger.warning(f"File cache get error for key {key}: {e}")
            self._stats["misses"] += 1
            return None

        self._stats["hits"] += 1
        return entry.access()

    async def set(self, key: str, value: Any, ttl_seconds: int) -> bool:
        """Set a value in file cache. `value` has to be JSON serializable."""
        cache_path = self._get_cache_path(key)
        data = json.dumps(CacheEntry(value, ttl_seconds).to_dict()).encode("utf-8")
        if self.config.compression:
            data = gzip.compress(data)

        # Check size limits
        limit = self.config.max_size_mb * 1024 * 1024
        if len(data) > limit:
            logger.warning(f"Cache entry too large for key {key}, skipping")
            return False

        try:
            cache_path.write_bytes(data)
            self._evict_down_to(limit)
        except OSError as e:
            logger.warning(f"File cache set error for key {key}: {e}")
            return False

        self._stats["sets"] += 1
        return True

    def _evict_down_to(self, limit: int) -> None:
        """Delete the oldest entries until the folder holds at most `limit` bytes."""
        entries = []
        for path in self.cache_dir.glob("*.cache"):
            try:
                info = path.stat()
            except FileNotFoundError:
                continue
            entries.append((info.st_mtime, info.st_size, path))
        total = sum(size for _, size, _ in entries)
        for _, size, path in sorted(entries):
            if total <= limit:
                break
            path.unlink(missing_ok=True)
            total -= size

    async def delete(self, key: str) -> bool:
        """Delete a value from file cache."""
        cache_path = self._get_cache_path(key)

        try:
            if cache_path.exists():
                cache_path.unlink()
                self._stats["deletes"] += 1
                return True
            return False
        except OSError as e:
            logger.warning(f"File cache delete error for key {key}: {e}")
            return False

    async def get_stats(self) -> dict[str, Any]:
        """Get file cache statistics."""
        try:
            sizes = [f.stat().st_size for f in self.cache_dir.glob("*.cache")]
        except OSError as e:
            return {"status": "error", "error": str(e)}

        return {
            "status": "active",
            "cache_dir": str(self.cache_dir),
            "total_files": len(sizes),
            "total_size_mb": sum(sizes) / (1024 * 1024),
            "hits": self._stats["hits"],
            "misses": self._stats["misses"],
            "sets": self._stats["sets"],
            "deletes": self._stats["deletes"],
            "hit_rate": self._stats["hits"] / max(self._stats["hits"] + self._stats["misses"], 1),
        }

    async def cleanup_expired(self) -> int:
        """Clean up expired and damaged cache files."""
        removed_count = 0
        try:
            for cache_file in self.cache_dir.glob("*.cache"):
                try:
                    expired = self._read_entry(cache_file).is_expired()
                except _UNREADABLE_ENTRY as e:
                    logger.warning(f"Error checking cache file {cache_file}: {e}")
                    expired = True
                if expired:
                    cache_file.unlink(missing_ok=True)
                    removed_count += 1

        except OSError as e:
            logger.warning(f"Error during cache cleanup: {e}")

        return removed_count


class CacheManager:
    """The cache the rest of the server uses. Without a usable folder, reads
    miss and writes are dropped."""

    def __init__(self, config: CacheConfig | None = None):
        self.config = config or CacheConfig()
        self.backend: FileCacheBackend | None = None
        if self.config.enabled:
            try:
                self.backend = FileCacheBackend(self.config)
            except OSError as e:
                logger.warning(f"File cache unavailable, continuing without it: {e}")

        self._cleanup_task: asyncio.Task | None = None
        self._start_cleanup_task()

    def _start_cleanup_task(self):
        """Start periodic cleanup task — no-op if called outside an async context."""
        if self.backend is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # Built from synchronous code. Expired entries are still dropped
            # when they are read.
            return
        self._cleanup_task = loop.create_task(self._periodic_cleanup(self.backend))

    async def _periodic_cleanup(self, backend: FileCacheBackend):
        """Periodically clean up expired entries."""
        while True:
            await asyncio.sleep(300)  # Clean up every 5 minutes
            removed = await backend.cleanup_expired()
            if removed > 0:
                logger.info(f"Cleaned up {removed} expired cache entries")

    async def get(self, key: str) -> Any | None:
        """Get a value from cache."""
        if self.backend is None:
            return None
        return await self.backend.get(self._make_key(key))

    async def set(self, key: str, value: Any, ttl_seconds: int | None = None) -> bool:
        """Set a value in cache."""
        if self.backend is None:
            return False
        ttl = ttl_seconds or self.config.ttl_seconds
        return await self.backend.set(self._make_key(key), value, ttl)

    async def get_stats(self) -> dict[str, Any]:
        """Get cache statistics."""
        stats = (
            {"status": "unavailable"} if self.backend is None else await self.backend.get_stats()
        )
        stats.update(
            {
                "enabled": self.backend is not None,
                "backend": "file",
                "default_ttl": self.config.ttl_seconds,
                "compression": self.config.compression,
            }
        )
        return stats

    def _make_key(self, key: str) -> str:
        """Create a cache key with namespace."""
        return f"rivalsearch:{key}"


# Global cache instance
_cache_instance: CacheManager | None = None


def get_cache_manager() -> CacheManager:
    """Get the global cache manager instance."""
    global _cache_instance
    if _cache_instance is None:
        _cache_instance = CacheManager()
    return _cache_instance

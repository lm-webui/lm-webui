"""
GGUF Download Manager with WebSocket Progress
Manages background downloads with real-time progress updates.
Includes security validation (SSRF protection) and async I/O.
"""
import asyncio
import aiohttp
import aiofiles
import os
import uuid
import logging
import socket
import ipaddress
from urllib.parse import urlparse
from typing import Dict, Optional
from pathlib import Path
from fastapi import WebSocket, WebSocketDisconnect

from app.core.error_handlers import safe_path, ValidationException
from app.search.fetch import blocked_host

logger = logging.getLogger(__name__)

# aiohttp's ClientSession defaults to a 300s *total* timeout. That silently capped every
# download at five minutes: a 4.3 GB checkpoint died at ~76% on every attempt, and no model
# large enough to be worth downloading could ever finish. Bound inactivity instead of
# duration — a slow-but-progressing transfer runs as long as it needs, while a stalled one
# still fails promptly.
DOWNLOAD_TIMEOUT = aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=120)

class GGUFDownloadManager:
    """Manages GGUF downloads with WebSocket progress tracking"""

    # Backoff between bundle retry attempts (seconds).
    RETRY_DELAYS = (2, 5, 10)
    
    def __init__(self):
        self.download_tasks = {}
        self.websocket_connections = {}
        self._cancel_flags: Dict[str, bool] = {}
        self._semaphore = asyncio.Semaphore(1)  # single-flight: one download at a time
        from app.core.config_manager import get_models_dir
        self.models_dir = get_models_dir() / "gguf"
        self.models_dir.mkdir(parents=True, exist_ok=True)
        self.allowed_domains = ['huggingface.co', 'hf.co', 'github.com', 'raw.githubusercontent.com']
    
    def _validate_url(self, url: str) -> bool:
        """
        Validate URL to prevent SSRF (Server-Side Request Forgery)
        Checks allowlist and ensures target IP is public.
        """
        try:
            parsed = urlparse(url)
            if parsed.scheme not in ('http', 'https'):
                logger.warning(f"Blocked invalid scheme: {parsed.scheme}")
                return False

            hostname = parsed.hostname
            if not hostname:
                return False

            # Shared literal/localhost guard (see app/search/fetch.py:blocked_host).
            if blocked_host(hostname):
                logger.warning(f"Blocked host: {hostname}")
                return False

            # 1. Allowlist Check
            if hostname in self.allowed_domains:
                return True

            # 2. DNS Resolution & IP Validation (for non-allowlisted domains)
            # Resolve hostname to IP
            try:
                ip = socket.gethostbyname(hostname)
            except socket.gaierror:
                logger.warning(f"Could not resolve hostname: {hostname}")
                return False

            ip_addr = ipaddress.ip_address(ip)

            # Block private, loopback, link-local, unspecified and reserved ranges
            if (ip_addr.is_private or ip_addr.is_loopback or ip_addr.is_link_local
                    or ip_addr.is_unspecified or ip_addr.is_reserved):
                logger.warning(f"Blocked private/local IP access: {hostname} -> {ip}")
                return False

            return True

        except Exception as e:
            logger.error(f"URL validation error: {e}")
            return False

    async def start_download(self, url: str, filename: str, target_dir: Optional[Path] = None) -> str:
        """
        Start a GGUF download with progress tracking

        Args:
            url: Download URL
            filename: Target filename
            target_dir: Optional target directory (e.g. a vision bundle folder);
                        defaults to the text-GGUF models dir.

        Returns:
            Task ID for progress tracking
        """
        # Validate URL before starting
        if not self._validate_url(url):
            raise ValueError("Invalid download URL. Domain not allowed or resolves to private IP.")

        # Single chokepoint for the client-supplied filename — both callers (gguf.py,
        # comfyui.py) route through here. Resolved before it can reach open(), and
        # re-raised as ValueError so each route's existing handler turns it into a 400.
        from app.services.gguf_manager import to_gguf_filename
        filename = to_gguf_filename(filename)
        dest_dir = target_dir if target_dir else self.models_dir
        try:
            safe_path(dest_dir, filename)
        except ValidationException:
            raise ValueError(f"Invalid filename: {filename}")

        task_id = str(uuid.uuid4())

        # Initialize task info
        self.download_tasks[task_id] = {
            "task_id": task_id,
            "url": url,
            "filename": filename,
            "status": "queued",
            "progress": 0,
            "downloaded_bytes": 0,
            "total_bytes": 0,
            "error": None
        }

        # Start background download (queued behind any in-progress download).
        asyncio.create_task(self._queued_download(task_id, url, filename, target_dir))

        return task_id

    async def _queued_download(self, task_id: str, url: str, filename: str, target_dir: Optional[Path] = None):
        """Run one download at a time; tasks waiting on the semaphore stay 'queued'."""
        async with self._semaphore:
            self.download_tasks[task_id].update({"status": "downloading"})
            await self._download_with_progress(task_id, url, filename, target_dir)

    async def _download_with_progress(self, task_id: str, url: str, filename: str, target_dir: Optional[Path] = None):
        """Single-file download: stream into its task dict, then notify websockets."""
        task = self.download_tasks[task_id]

        async def notify():
            await self._notify_websockets(task_id)

        await self._fetch_file(task, url, filename, target_dir,
                               is_cancelled=lambda: self._cancel_flags.get(task_id, False),
                               notify=notify)
        await notify()

    async def _fetch_file(self, task: Dict, url: str, filename: str,
                          target_dir: Optional[Path], is_cancelled=None, notify=None) -> str:
        """Stream one file into `task` (status/downloaded_bytes/total_bytes/progress/error).

        Returns the final status: "exists" | "completed" | "failed" | "cancelled".
        Shared by the single-file path and bundle downloads, so resume (`.part` + Range),
        the size integrity check and the error handling live in one place.
        """
        async def tick():
            if notify:
                await notify()

        file_path: Optional[Path] = None
        partial_path: Optional[Path] = None
        try:
            dest_dir = target_dir if target_dir else self.models_dir
            dest_dir.mkdir(parents=True, exist_ok=True)
            file_path = dest_dir / filename
            partial_path = dest_dir / f"{filename}.part"

            if file_path.exists():
                size = file_path.stat().st_size
                task.update({"status": "exists", "progress": 100, "downloaded_bytes": size,
                             "total_bytes": size, "error": None})
                await tick()
                return "exists"

            task.update({"status": "downloading", "progress": task.get("progress", 0), "error": None})
            await tick()

            downloaded = partial_path.stat().st_size if partial_path.exists() else 0
            headers = {"Range": f"bytes={downloaded}-"} if downloaded else {}
            async with aiohttp.ClientSession(timeout=DOWNLOAD_TIMEOUT) as session:
                async with session.get(url, headers=headers) as response:
                    if response.status not in (200, 206):
                        task.update({"status": "failed", "http_status": response.status,
                                     "error": f"Download failed with status {response.status}"})
                        return "failed"

                    resumed = response.status == 206 and downloaded > 0
                    if not resumed:
                        downloaded = 0
                    content_range = response.headers.get("Content-Range", "")
                    total_size = 0
                    if "/" in content_range:
                        try:
                            total_size = int(content_range.rsplit("/", 1)[1])
                        except ValueError:
                            total_size = 0
                    if not total_size:
                        total_size = int(response.headers.get('content-length', 0)) + downloaded

                    task.update({"total_bytes": total_size})
                    await tick()
                    logger.info(f"Download started: {filename} ({total_size // (1024*1024)} MB)")

                    async with aiofiles.open(partial_path, 'ab' if resumed else 'wb') as f:
                        chunk_count = 0
                        last_notified_bytes = 0
                        async for chunk in response.content.iter_chunked(8192):
                            if is_cancelled and is_cancelled():
                                task.update({"status": "cancelled", "downloaded_bytes": downloaded,
                                             "total_bytes": total_size, "error": "Download cancelled"})
                                return "cancelled"
                            if chunk:
                                await f.write(chunk)
                                downloaded += len(chunk)
                                chunk_count += 1
                                progress = (downloaded / total_size * 100) if total_size > 0 else 0
                                task.update({"downloaded_bytes": downloaded, "progress": round(progress, 2)})
                                if chunk_count == 1 or downloaded - last_notified_bytes >= 1024 * 1024 or chunk_count % 50 == 0:
                                    await tick()
                                    last_notified_bytes = downloaded

                    if total_size > 0 and downloaded != total_size:
                        error_msg = (f"Download incomplete: got {downloaded} bytes, expected {total_size}. "
                                     "Partial file preserved for retry.")
                        logger.error(f"{filename}: {error_msg}")
                        task.update({"status": "failed", "resumable": True, "error": error_msg,
                                     "downloaded_bytes": downloaded, "total_bytes": total_size})
                        return "failed"

                    logger.info(f"Download completed: {filename}")

            partial_path.replace(file_path)
            file_size = file_path.stat().st_size
            task.update({"status": "completed", "progress": 100,
                         "downloaded_bytes": file_size, "total_bytes": file_size, "error": None})
            return "completed"

        except Exception as e:
            reason = str(e) or type(e).__name__
            error_msg = f"Download failed: {reason}"
            logger.error(f"Download error for {filename}: {reason}")
            task.update({
                "status": "failed",
                "error": error_msg,
                "resumable": bool(partial_path and partial_path.exists()),
                "downloaded_bytes": partial_path.stat().st_size if partial_path and partial_path.exists() else 0,
            })
            return "failed"

    # ── Bundles: one task that fetches every file of a model ──────────────

    async def start_bundle(self, files: list, label: str) -> str:
        """Start one task that downloads every file (diffusion + encoder + VAE) in order.

        `files`: [{"url", "filename", "target_dir" (Path|str), "size_bytes"}]. Each file is
        retried up to 3 times on transient errors (resuming from its .part); the task's
        progress is the byte-weighted aggregate of all its files.
        """
        entries = []
        for f in files:
            if not self._validate_url(f["url"]):
                raise ValueError("Invalid download URL. Domain not allowed or resolves to private IP.")
            from app.services.gguf_manager import to_gguf_filename
            fname = to_gguf_filename(f["filename"])
            target_dir = f.get("target_dir")
            dest_dir = Path(target_dir) if target_dir else self.models_dir
            try:
                safe_path(dest_dir, fname)
            except ValidationException:
                raise ValueError(f"Invalid filename: {fname}")
            size = int(f.get("size_bytes") or 0)
            entries.append({
                "url": f["url"], "filename": fname, "target_dir": str(dest_dir),
                "size_bytes": size, "status": "pending", "progress": 0,
                "downloaded_bytes": 0, "total_bytes": 0, "attempts": 0, "error": None,
            })

        task_id = str(uuid.uuid4())
        total = sum(e["size_bytes"] for e in entries)
        self.download_tasks[task_id] = {
            "task_id": task_id, "kind": "bundle", "label": label,
            "status": "queued",
            "progress": 0, "downloaded_bytes": 0, "total_bytes": total,
            "error": None, "files": entries,
        }
        asyncio.create_task(self._queued_bundle(task_id))
        return task_id

    def _aggregate(self, task: Dict):
        """Recompute the bundle's aggregate progress from its files."""
        total = 0
        done = 0
        for f in task["files"]:
            f_total = f["total_bytes"] or f["size_bytes"]
            total += f_total
            done += f_total if f["status"] in ("completed", "exists") else min(f["downloaded_bytes"], f_total)
        task["total_bytes"] = total
        task["downloaded_bytes"] = done
        task["progress"] = round(done / total * 100, 2) if total > 0 else 0

    async def _queued_bundle(self, task_id: str):
        async with self._semaphore:
            task = self.download_tasks[task_id]
            task.update({"status": "downloading"})
            await self._notify_websockets(task_id)

            async def notify():
                self._aggregate(task)
                await self._notify_websockets(task_id)

            for f in task["files"]:
                if self._cancel_flags.get(task_id):
                    break
                status = "failed"
                for attempt in range(1, 4):
                    f["attempts"] = attempt
                    f.pop("http_status", None)
                    status = await self._fetch_file(
                        f, f["url"], f["filename"], Path(f["target_dir"]),
                        is_cancelled=lambda: self._cancel_flags.get(task_id, False),
                        notify=notify,
                    )
                    await notify()
                    if status in ("completed", "exists", "cancelled"):
                        break
                    # Permanent HTTP failures (bad URL, missing/gated file) don't improve on retry.
                    if f.get("http_status") and f["http_status"] not in (429, 500, 502, 503, 504):
                        break
                    if attempt < 3:
                        logger.warning(f"Retrying {f['filename']} (attempt {attempt + 1}/3): {f.get('error')}")
                        await asyncio.sleep(self.RETRY_DELAYS[attempt - 1])
                if status not in ("completed", "exists"):
                    break

            if self._cancel_flags.get(task_id):
                task.update({"status": "cancelled", "error": "Download cancelled by user"})
            elif any(f["status"] not in ("completed", "exists") for f in task["files"]):
                failed = next(f for f in task["files"] if f["status"] not in ("completed", "exists"))
                task.update({"status": "failed",
                             "error": f"{failed['filename']}: {failed.get('error') or 'download failed'}"})
            else:
                task.update({"status": "completed", "progress": 100, "error": None})
            self._aggregate(task)
            await self._notify_websockets(task_id)

    async def _notify_websockets(self, task_id: str):
        """
        Notify all WebSocket connections about download progress
        
        Args:
            task_id: Download task ID
        """
        task_info = self.download_tasks.get(task_id)
        if not task_info:
            return
        
        # Get connections for this task
        connections = self.websocket_connections.get(task_id, [])
        
        # Remove disconnected clients
        active_connections = []
        for websocket in connections:
            try:
                await websocket.send_json(task_info)
                active_connections.append(websocket)
            except:
                # Client disconnected
                pass
        
        # Update connections list
        if active_connections:
            self.websocket_connections[task_id] = active_connections
        else:
            self.websocket_connections.pop(task_id, None)
    
    async def register_websocket(self, task_id: str, websocket: WebSocket):
        """
        Register a WebSocket connection for progress updates
        
        Args:
            task_id: Download task ID
            websocket: WebSocket connection
        """
        if task_id not in self.websocket_connections:
            self.websocket_connections[task_id] = []
        
        self.websocket_connections[task_id].append(websocket)
        
        # Send current status immediately
        task_info = self.download_tasks.get(task_id)
        if task_info:
            try:
                await websocket.send_json(task_info)
            except:
                pass
    
    def unregister_websocket(self, task_id: str, websocket: WebSocket):
        """
        Unregister a WebSocket connection
        
        Args:
            task_id: Download task ID
            websocket: WebSocket connection
        """
        if task_id in self.websocket_connections:
            connections = self.websocket_connections[task_id]
            if websocket in connections:
                connections.remove(websocket)
            
            # Clean up empty lists
            if not connections:
                self.websocket_connections.pop(task_id, None)
    
    def get_download_status(self, task_id: str) -> Optional[Dict]:
        """
        Get download task status
        
        Args:
            task_id: Download task ID
            
        Returns:
            Task status dictionary or None if not found
        """
        return self.download_tasks.get(task_id)
    
    def cancel_download(self, task_id: str) -> bool:
        """
        Cancel a download task
        
        Args:
            task_id: Download task ID
            
        Returns:
            True if task was found and cancelled, False otherwise
        """
        if task_id in self.download_tasks:
            self._cancel_flags[task_id] = True
            task = self.download_tasks[task_id]
            # A queued task hasn't touched the network yet; mark it now. A running one is
            # flipped by the chunk loop in _fetch_file as soon as it checks the flag.
            if task.get("status") in ("queued", "pending"):
                task.update({"status": "cancelled", "error": "Download cancelled by user"})
            return True
        
        return False
    
    def get_active_downloads(self) -> Dict[str, Dict]:
        """
        Get all active download tasks
        
        Returns:
            Dictionary of active download tasks
        """
        active_tasks = {}
        for task_id, task_info in self.download_tasks.items():
            if task_info.get('status') in ['queued', 'downloading']:
                active_tasks[task_id] = task_info
        
        return active_tasks
    
    def cleanup_completed_tasks(self, older_than_hours: int = 24):
        """
        Clean up completed download tasks older than specified hours
        
        Args:
            older_than_hours: Remove tasks older than this many hours
        """
        # This would implement cleanup logic for completed tasks
        # For now, it's a placeholder for future implementation
        pass


# Global instance
gguf_downloader = GGUFDownloadManager()

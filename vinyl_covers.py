"""Paced Spotify variant lookups shared by the manual tool and the owner screen."""

import math
import threading
import time

import requests

from vinyl_library import VinylCatalogError, cache_grid_images, grid_key, grid_plan


def lookup_covers(backend, records, progress, pause):
    """Return confirmed updates even when Spotify stops the batch part way through."""
    updates = {}
    token = backend.get_client_token()
    if not token:
        return updates, "credentials", 60
    for number, record in enumerate(records, 1):
        if number > 1:
            pause(2)
        album_id = record["uri"].rsplit(":", 1)[1]
        try:
            response = backend._album_response(album_id, token)
            status = response.status_code
            if status == 200:
                variant = backend._verified_grid_image(response.json(), album_id, record["image"])
                if variant:
                    updates[grid_key(record)] = variant["grid_image"]
            elif status == 429:
                value = response.headers.get("Retry-After", "")
                wait = max(1, int(value)) if value.isdecimal() and len(value) <= 9 else 60
                return updates, "limited", wait
            elif status != 404:
                return updates, "credentials" if status in (401, 403) else "spotify", 60
        except (requests.RequestException, ValueError):
            return updates, "network", 30
        progress(number, len(updates))
    return updates, "", 0


class CoverRefresh:
    """One shared inventory, one on-demand worker. Never hold the lock across I/O to Spotify."""

    def __init__(self, backend, pause=time.sleep):
        self.backend = backend
        self.pause = pause
        self.lock = threading.Lock()
        self.running = False
        self.checked = self.planned = self.saved = 0
        self.problem = ""
        self.retry_at = 0
        self.revision = 0

    def _progress(self, checked, matched):
        with self.lock:
            self.checked = checked

    def _run(self, path, records):
        saved = 0
        problem, delay = "failed", 30
        try:
            updates, problem, delay = lookup_covers(self.backend, records, self._progress, self.pause)
            if updates:
                saved = cache_grid_images(path, updates)
        except (OSError, VinylCatalogError):
            problem, delay = "storage", max(delay, 30)
        except Exception as error:  # noqa: BLE001 - contain failures at the worker boundary.
            # Keep the server usable without exposing upstream details or album IDs.
            print(f"Cover refresh stopped ({type(error).__name__})")
            problem, delay = "failed", max(delay, 30)
        finally:
            with self.lock:
                self.saved = saved
                if saved:
                    self.revision += 1
                self.running = False
                self.problem = problem
                self.retry_at = time.monotonic() + delay

    def status(self, start=False):
        with self.lock:
            path = self.backend.VINYLS_FILE
            counts, pending = grid_plan(path)
            retry = max(0, math.ceil(self.retry_at - time.monotonic()))
            if start and not self.running and not retry:
                self.checked = self.saved = 0
                self.planned = len(pending)
                self.problem = ""
                if pending:
                    self.running = True
                    try:
                        threading.Thread(
                            target=self._run, args=(path, pending), name="vinyl-covers", daemon=True
                        ).start()
                    except RuntimeError:
                        self.running = False
                        self.problem = "failed"
            return dict(
                **counts,
                running=self.running,
                checked=self.checked,
                planned=self.planned,
                saved=self.saved,
                problem=self.problem,
                retry_after=retry,
            )

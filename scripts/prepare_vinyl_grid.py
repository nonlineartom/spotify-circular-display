"""Check for smaller Spotify covers for existing Vinyl records. Dry run by default."""

import argparse
import io
import os
import secrets
import sys
import time
from contextlib import redirect_stdout
from pathlib import Path

import requests

# Use the same app configuration and credential flow as the display.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vinyl_library import VinylCatalogError, cache_grid_images, grid_key, load_vinyls


def prepare(backend, path, write_cache=False):
    records = load_vinyls(path)
    if not records:
        print("No usable records. Check the catalog path and format.")
        return 1
    pending = [r for r in records if not r.get("grid_image") and grid_key(r)]
    cached = sum("grid_image" in r for r in records)
    print(f"Records {len(records)}, cached {cached}, to check {len(pending)}", flush=True)
    if not pending:
        return 0
    with redirect_stdout(io.StringIO()):
        token = backend.get_client_token()
    if not token:
        print("Spotify catalog credentials unavailable. No changes made.")
        return 1

    updates = {}
    stopped = None
    for number, record in enumerate(pending, 1):
        if number > 1:
            time.sleep(2)
        album_id = record["uri"].rsplit(":", 1)[1]
        try:
            response = backend._album_response(album_id, token)
            if response.status_code == 404:
                continue
            if response.status_code != 200:
                stopped = f"Stopped on Spotify HTTP {response.status_code}."
                if response.status_code == 429:
                    delay = response.headers.get("Retry-After", "")
                    if delay.isdecimal():
                        stopped += f" Wait at least {delay} seconds before trying again."
                break
            variant = backend._verified_grid_image(response.json(), album_id, record["image"])
        except (requests.RequestException, ValueError):
            stopped = "Stopped on a network or response error."
            break
        if variant:
            updates[grid_key(record)] = variant["grid_image"]
        if number % 10 == 0:
            print(f"Checked {number}, matched {len(updates)}", flush=True)

    if stopped:
        print(stopped)
    if write_cache and updates:
        try:
            saved = cache_grid_images(path, updates)
        except (OSError, VinylCatalogError):
            print("Could not update the grid index. Catalog unchanged.")
            return 1
        print(f"Matched {len(updates)}, indexed {saved}. Catalog unchanged.")
    else:
        print(f"Matched {len(updates)}. No changes made.")
    return int(bool(stopped))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, help="Override the configured Vinyl catalog")
    parser.add_argument(
        "--write-cache",
        action="store_true",
        help="Store matched URLs in a separate local index beside the catalog",
    )
    args = parser.parse_args()
    # Importing the web app must not generate a session secret in config.json.
    os.environ["FLASK_SECRET_KEY"] = secrets.token_urlsafe(32)
    os.environ["SPOTIFY_DISPLAY_DISABLE_BACKGROUND"] = "1"
    import server

    return prepare(server, args.catalog or server.VINYLS_FILE, args.write_cache)


if __name__ == "__main__":
    sys.exit(main())

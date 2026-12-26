"""Check for smaller Spotify covers for existing Vinyl records. Dry run by default."""

import argparse
import io
import os
import secrets
import sys
import time
from contextlib import redirect_stdout
from pathlib import Path

# Use the same app configuration and credential flow as the display.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vinyl_covers import lookup_covers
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
    def progress(number, matched):
        if number % 10 == 0:
            print(f"Checked {number}, matched {matched}", file=output, flush=True)

    output = sys.stdout
    with redirect_stdout(io.StringIO()):
        updates, stopped, delay = lookup_covers(backend, pending, progress, time.sleep)
    if stopped:
        print(f"Cover refresh stopped ({stopped}). Wait at least {delay} seconds before trying again.")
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

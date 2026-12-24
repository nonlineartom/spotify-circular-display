#!/usr/bin/env python3
"""Print a brief for the next radio playlist from the songs marked love or ehhh.

    python3 scripts/radio_feedback.py [radio_ratings.json]

The radio keeps only each song's ID and title. Its style and lyrics come from
Suno, which needs no sign-in for them.
"""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import urllib.error
import urllib.request

RATINGS = Path(__file__).resolve().parents[1] / "radio_ratings.json"


def clip(song):
    """The song as Suno describes it, or None if it has been deleted."""
    request = urllib.request.Request(f"https://studio-api.prod.suno.com/api/clip/{song}",
                                     headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise


def main(path=RATINGS):
    try:
        ratings = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        ratings = {}
    if not ratings:
        print("No songs have been rated yet.")
        return
    with ThreadPoolExecutor(4) as pool:
        details = dict(zip(ratings, pool.map(clip, ratings)))
    groups = {name: [song for song in ratings if ratings[song]["rating"] == name] for name in ("love", "ehhh")}
    terms = {name: Counter(term for song in songs for term in styles(details[song])) for name, songs in groups.items()}

    print(f"# Radio feedback: {len(groups['love'])} loved, {len(groups['ehhh'])} ehhh\n")
    print("| Style | Loved | Ehhh |\n|---|---|---|")
    everything = terms["love"] + terms["ehhh"]
    for term in sorted(everything, key=lambda t: (terms["ehhh"][t] - terms["love"][t], -everything[t], t)):
        print(f"| {term} | {terms['love'][term]} | {terms['ehhh'][term]} |")
    for name, heading in (("love", "Loved"), ("ehhh", "Ehhh")):
        print(f"\n## {heading}")
        for song in groups[name]:
            print(f"\n### {ratings[song]['title']}\n")
            if not details[song]:
                print("Suno no longer has this song.")
                continue
            metadata = details[song].get("metadata") or {}
            print(f"- Style: {metadata.get('tags') or 'none'}")
            print(f"- Excluded: {metadata.get('negative_tags') or 'none'}\n")
            print(metadata.get("prompt") or "No lyrics.")


def styles(details):
    tags = ((details or {}).get("metadata") or {}).get("tags") or ""
    return {term.strip().lower() for term in tags.split(",") if term.strip()}


if __name__ == "__main__":
    main(*sys.argv[1:2])

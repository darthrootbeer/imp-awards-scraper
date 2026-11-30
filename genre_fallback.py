#!/usr/bin/env python3
"""
Backup genre sources for movies the TMDb lookup does not know yet.

New movies often have an IMDb page and posters weeks before TMDb lists their
genres. Without genres, the horror blocklist has nothing to check, so horror
posters slipped into the digest (The Ones Above, 2026-11-30).

Two backups, in order:
1. MDBList, by IMDb ID (needs MDBLIST_API_KEY).
2. Claude looks at the poster image itself and says whether the movie is
   horror (needs the `claude` command and CLAUDE_CODE_OAUTH_TOKEN). Only runs
   for posters still unknown after MDBList, usually about one a day.

Every function fails soft: a missing key, network error or bad answer just
means "still unknown", and the poster is sent with a "Genre unknown" tag.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from typing import Dict, List, Optional

import requests

MDBLIST_URL = "https://api.mdblist.com/imdb/movie/{imdb_id}"
CLAUDE_MODEL = "sonnet"
CLAUDE_TIMEOUT_SECONDS = 240


def mdblist_genres(imdb_id: Optional[str], timeout: int = 20) -> List[str]:
    """Genres from MDBList for an IMDb ID, or [] if unknown or unavailable."""
    key = os.getenv("MDBLIST_API_KEY")
    if not key or not imdb_id:
        return []
    try:
        resp = requests.get(MDBLIST_URL.format(imdb_id=imdb_id),
                            params={"apikey": key}, timeout=timeout)
        if resp.status_code != 200:
            return []
        genres = resp.json().get("genres") or []
    except Exception:
        return []
    names = []
    for g in genres:
        name = g.get("title") if isinstance(g, dict) else g
        if name:
            # MDBList says "Sci-Fi"; the blocklist uses TMDb's names.
            name = {"Sci-Fi": "Science Fiction"}.get(str(name), str(name))
            names.append(name.strip().title() if name.islower() else name)
    return names


def claude_available() -> bool:
    return bool(shutil.which("claude") and os.getenv("CLAUDE_CODE_OAUTH_TOKEN"))


PROMPT = """You are sorting new movie posters for a daily email that excludes horror films.
For each poster below, open the image file with the Read tool and look at it.
Decide whether the movie is a horror film, using the image and the title.
Horror includes supernatural, slasher, creature, body horror and gory
psychological horror. A thriller or dark drama with no horror cues is not horror.

Posters:
{items}

Reply with only a JSON array, one object per poster, in this exact shape:
[{{"id": "<id>", "verdict": "horror" | "not_horror" | "unsure", "genres": ["<1 to 3 likely genres>"]}}]
Use "unsure" when the poster does not make it clear."""


def classify_posters(posters: List[Dict[str, str]]) -> Dict[str, Dict]:
    """
    Ask Claude to judge each poster from its image.

    posters: [{"id": ..., "path": image file, "title": ..., "year": ...}]
    Returns {id: {"verdict": "horror"|"not_horror"|"unsure", "genres": [...]}}.
    Posters it could not judge are left out.
    """
    if not posters or not claude_available():
        return {}

    with tempfile.TemporaryDirectory() as work:
        lines = []
        for i, poster in enumerate(posters):
            # Copy each image into the working folder so Claude reads only these.
            name = f"poster_{i}.jpg"
            shutil.copyfile(poster["path"], os.path.join(work, name))
            lines.append(f'- id: {poster["id"]} | file: {os.path.join(work, name)} | '
                         f'title: {poster.get("title")} ({poster.get("year")})')
        prompt = PROMPT.format(items="\n".join(lines))
        cmd = [
            "claude", "-p",
            "--model", CLAUDE_MODEL,
            "--system-prompt", "You classify movie posters. Answer in JSON only.",
            "--tools", "Read",
            "--allowedTools", "Read",
            "--disable-slash-commands",
            "--no-session-persistence",
            "--setting-sources", "project",
            "--strict-mcp-config",
            "--output-format", "json",
        ]
        try:
            proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True,
                                  cwd=work, timeout=CLAUDE_TIMEOUT_SECONDS)
        except Exception as exc:
            print(f"  Poster check by Claude failed to run: {exc}")
            return {}

    if proc.returncode != 0:
        print(f"  Poster check by Claude exited {proc.returncode}: {proc.stderr.strip()[:200]}")
        return {}
    try:
        text = json.loads(proc.stdout).get("result", "")
        match = re.search(r"\[.*\]", text, re.S)
        answers = json.loads(match.group(0)) if match else []
    except Exception:
        print("  Poster check by Claude gave an answer that could not be read")
        return {}

    results: Dict[str, Dict] = {}
    for item in answers:
        if not isinstance(item, dict) or "id" not in item:
            continue
        verdict = item.get("verdict")
        if verdict not in ("horror", "not_horror", "unsure"):
            verdict = "unsure"
        genres = [str(g).strip().title() for g in (item.get("genres") or []) if str(g).strip()][:3]
        results[str(item["id"])] = {"verdict": verdict, "genres": genres}
    return results

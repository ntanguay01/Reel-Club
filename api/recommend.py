"""Genre recommendations: picks 10 movies in a genre, skipping ones the member has already seen."""
import asyncio
import random

from . import tmdb

# TMDB's movie genres (name -> id). Fixed list, so the bot and the filter always agree.
GENRES = {
    "Action": 28,
    "Adventure": 12,
    "Animation": 16,
    "Comedy": 35,
    "Crime": 80,
    "Documentary": 99,
    "Drama": 18,
    "Family": 10751,
    "Fantasy": 14,
    "History": 36,
    "Horror": 27,
    "Music": 10402,
    "Mystery": 9648,
    "Romance": 10749,
    "Science Fiction": 878,
    "TV Movie": 10770,
    "Thriller": 53,
    "War": 10752,
    "Western": 37,
}
ALIASES = {"sci-fi": "Science Fiction", "scifi": "Science Fiction", "sci fi": "Science Fiction"}

# Quality filters, strictest first: (minimum TMDB votes, minimum TMDB rating).
# If a strict filter leaves fewer than 10 unseen movies (small genres, or a member who has
# seen most of them), the next looser filter is tried.
TIERS = [(500, 6.5), (200, 6.0), (100, 5.5)]
MAX_PAGES = 5  # 20 movies per page, most popular first, so the pool is at most 100 movies
RESULT_COUNT = 10


def find_genre(name: str) -> tuple[str, int] | None:
    """Case-insensitive lookup. Returns (official name, TMDB id) or None."""
    key = name.strip().lower()
    key = ALIASES.get(key, key).lower()
    for official, genre_id in GENRES.items():
        if official.lower() == key:
            return official, genre_id
    return None


async def recommend(genre_id: int, seen: set[int]) -> list[dict]:
    """Pick up to 10 random well-rated movies in the genre that are not in `seen`."""
    unseen: list[dict] = []
    for min_votes, min_rating in TIERS:
        first = await tmdb.discover_movies(genre_id, min_votes, min_rating, 1)
        pages = min(first["total_pages"], MAX_PAGES)
        rest = await asyncio.gather(
            *(tmdb.discover_movies(genre_id, min_votes, min_rating, p) for p in range(2, pages + 1))
        )
        pool = {m["tmdb_id"]: m for m in first["results"] + [m for r in rest for m in r["results"]]}
        unseen = [m for m in pool.values() if m["tmdb_id"] not in seen]
        if len(unseen) >= RESULT_COUNT:
            break
    return random.sample(unseen, min(RESULT_COUNT, len(unseen)))

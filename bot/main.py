"""ReelClub Discord bot: the client tier. Captures slash commands and calls the API."""
import logging
import os
from typing import Optional

import discord
from discord import app_commands
from dotenv import load_dotenv

load_dotenv()

from .api_client import APIError, ReelClubAPI  # noqa: E402

log = logging.getLogger("reelclub")


class ReelClubBot(discord.Client):
    def __init__(self) -> None:
        super().__init__(intents=discord.Intents.default())
        self.tree = app_commands.CommandTree(self)
        self.api = ReelClubAPI(os.getenv("API_URL", "http://127.0.0.1:8000"), os.getenv("API_KEY"))

    async def setup_hook(self) -> None:
        await self.api.start()
        guild_id = os.getenv("DISCORD_GUILD_ID")
        if guild_id:  # instant sync to one test server
            guild = discord.Object(id=int(guild_id))
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
            # remove the old global copies so commands don't show up twice
            self.tree.clear_commands(guild=None)
            await self.tree.sync()
        else:  # global sync (can take up to an hour to appear)
            await self.tree.sync()

    async def close(self) -> None:
        await self.api.close()
        await super().close()


bot = ReelClubBot()


# ---------------------------------------------------------------- helpers
async def title_autocomplete(interaction: discord.Interaction, current: str):
    """Suggest movies as the user types. The value is 'tmdb:<id>' so the pick is unambiguous."""
    if len(current) < 2:
        return []
    try:
        results = await bot.api.search_titles(current)
    except APIError:
        return []
    return [
        app_commands.Choice(
            name=f"{r['title']} ({r['release_year'] or 'n/a'})"[:100], value=f"tmdb:{r['tmdb_id']}"
        )
        for r in results[:10]
    ]


async def resolve_title(text: str) -> int:
    """Turn an autocomplete pick or free-typed title into a TMDB id."""
    text = text.strip()
    if text.startswith("tmdb:") and text[5:].isdigit():
        return int(text[5:])
    results = await bot.api.search_titles(text)
    if not results:
        raise APIError(404, f'No movie found matching "{text}".')
    return results[0]["tmdb_id"]


def label(r: dict) -> str:
    year = f" ({r['release_year']})" if r.get("release_year") else ""
    return f"{r['title']}{year}"


def fmt_score(score: float) -> str:
    return f"{score:.1f}"


def check_score(score: Optional[float]) -> Optional[float]:
    """Scores may have at most one decimal place, like 7.5."""
    if score is None:
        return None
    if abs(score * 10 - round(score * 10)) > 1e-6:
        raise APIError(400, "Scores can have at most one decimal place, like 7.5.")
    return round(score, 1)


def fmt_runtime(minutes: int) -> str:
    return f"{minutes // 60}h {minutes % 60}m"


def rating_embed(r: dict, heading: str) -> discord.Embed:
    embed = discord.Embed(
        title=f"{heading}: {label(r)}",
        description=f"**{fmt_score(r['score'])}/10**" + (f"\n{r['review']}" if r.get("review") else ""),
        color=discord.Color.gold(),
    )
    embed.set_footer(text=r["username"])
    return embed


# --------------------------------------------------------------- commands
@bot.tree.command(name="info", description="Look up a movie: poster, cast, runtime, and where to stream it")
@app_commands.describe(title="Start typing a movie title")
@app_commands.autocomplete(title=title_autocomplete)
@app_commands.guild_only()
async def info(interaction: discord.Interaction, title: str):
    await interaction.response.defer()
    tmdb_id = await resolve_title(title)
    m = await bot.api.get_title(tmdb_id, guild_id=str(interaction.guild_id))

    embed = discord.Embed(
        title=label(m),
        url=f"https://www.themoviedb.org/movie/{m['tmdb_id']}",
        description=(m.get("overview") or "No synopsis available.")[:1000],
        color=discord.Color.blurple(),
    )
    if m.get("poster_url"):
        embed.set_thumbnail(url=m["poster_url"])
    if m.get("runtime"):
        embed.add_field(name="Runtime", value=fmt_runtime(m["runtime"]))
    if m.get("director"):
        embed.add_field(name="Director", value=m["director"])
    if m.get("genres"):
        embed.add_field(name="Genres", value=", ".join(m["genres"]))
    if m.get("cast"):
        embed.add_field(name="Cast", value=", ".join(m["cast"]), inline=False)
    if m.get("tmdb_score"):
        embed.add_field(name="TMDB score", value=f"{m['tmdb_score']}/10")
    club = m.get("club_rating") or {}
    if club.get("count"):
        embed.add_field(name="Club rating", value=f"{fmt_score(club['average'])}/10 ({club['count']} ratings)")
    else:
        embed.add_field(name="Club rating", value="No ratings yet")
    where = ", ".join(m["streaming"]) if m.get("streaming") else "Not available to stream"
    embed.add_field(name=f"Streaming ({m['watch_region']})", value=where, inline=False)
    embed.set_footer(text="Data from TMDB")
    await interaction.followup.send(embed=embed)


@bot.tree.command(name="rate", description="Rate a movie from 1 to 10, with an optional review")
@app_commands.describe(title="Start typing a movie title", score="Your score from 1 to 10, one decimal allowed (like 7.5)", review="Optional review")
@app_commands.autocomplete(title=title_autocomplete)
@app_commands.guild_only()
async def rate(
    interaction: discord.Interaction,
    title: str,
    score: app_commands.Range[float, 1.0, 10.0],
    review: Optional[app_commands.Range[str, 1, 1000]] = None,
):
    await interaction.response.defer()
    score = check_score(score)
    tmdb_id = await resolve_title(title)
    rating = await bot.api.create_rating(
        guild_id=str(interaction.guild_id),
        discord_id=str(interaction.user.id),
        username=interaction.user.display_name,
        tmdb_id=tmdb_id,
        score=score,
        review=review,
    )
    await interaction.followup.send(embed=rating_embed(rating, "Rating saved"))


@bot.tree.command(name="ratings", description="See everyone's ratings and reviews for a movie")
@app_commands.describe(title="Start typing a movie title")
@app_commands.autocomplete(title=title_autocomplete)
@app_commands.guild_only()
async def ratings(interaction: discord.Interaction, title: str):
    await interaction.response.defer()
    guild_id = str(interaction.guild_id)
    tmdb_id = await resolve_title(title)
    movie = await bot.api.get_title(tmdb_id, guild_id=guild_id)
    rows = await bot.api.list_ratings(guild_id, tmdb_id=tmdb_id)

    embed = discord.Embed(title=f"Club ratings: {label(movie)}", color=discord.Color.gold())
    if not rows:
        embed.description = "No ratings yet. Be the first with `/rate`."
    else:
        club = movie["club_rating"]
        lines = [f"**Average: {fmt_score(club['average'])}/10** from {club['count']} rating(s)\n"]
        for r in rows:
            line = f"**{r['username']}**: {fmt_score(r['score'])}/10"
            if r.get("review"):
                review = r["review"]
                line += f"\n> {review[:150]}{'...' if len(review) > 150 else ''}"
            lines.append(line)
        embed.description = "\n".join(lines)[:4000]
    if movie.get("poster_url"):
        embed.set_thumbnail(url=movie["poster_url"])
    await interaction.followup.send(embed=embed)


@bot.tree.command(name="myratings", description="See the movies you've rated in this server")
@app_commands.guild_only()
async def myratings(interaction: discord.Interaction):
    await interaction.response.defer()
    rows = await bot.api.list_ratings(
        str(interaction.guild_id), discord_id=str(interaction.user.id), limit=15
    )
    embed = discord.Embed(
        title=f"{interaction.user.display_name}'s ratings", color=discord.Color.gold()
    )
    embed.description = (
        "\n".join(f"**{label(r)}**: {fmt_score(r['score'])}/10" for r in rows)
        if rows
        else "You haven't rated anything yet. Try `/rate`."
    )
    await interaction.followup.send(embed=embed)


@bot.tree.command(name="editrating", description="Change your score or review for a movie")
@app_commands.describe(title="Start typing a movie title", score="New score from 1 to 10, one decimal allowed", review="New review")
@app_commands.autocomplete(title=title_autocomplete)
@app_commands.guild_only()
async def editrating(
    interaction: discord.Interaction,
    title: str,
    score: Optional[app_commands.Range[float, 1.0, 10.0]] = None,
    review: Optional[app_commands.Range[str, 1, 1000]] = None,
):
    await interaction.response.defer()
    score = check_score(score)
    if score is None and review is None:
        raise APIError(400, "Give a new score, a new review, or both.")
    mine = await find_my_rating(interaction, title)
    changes = {"discord_id": str(interaction.user.id)}
    if score is not None:
        changes["score"] = score
    if review is not None:
        changes["review"] = review
    updated = await bot.api.update_rating(mine["id"], **changes)
    await interaction.followup.send(embed=rating_embed(updated, "Rating updated"))


@bot.tree.command(name="deleterating", description="Delete your rating for a movie")
@app_commands.describe(title="Start typing a movie title")
@app_commands.autocomplete(title=title_autocomplete)
@app_commands.guild_only()
async def deleterating(interaction: discord.Interaction, title: str):
    await interaction.response.defer()
    mine = await find_my_rating(interaction, title)
    await bot.api.delete_rating(mine["id"], str(interaction.user.id))
    await interaction.followup.send(f"Deleted your rating for **{label(mine)}**.")


async def find_my_rating(interaction: discord.Interaction, title: str) -> dict:
    tmdb_id = await resolve_title(title)
    rows = await bot.api.list_ratings(
        str(interaction.guild_id), tmdb_id=tmdb_id, discord_id=str(interaction.user.id), limit=1
    )
    if not rows:
        raise APIError(404, "You haven't rated that movie yet. Use `/rate` first.")
    return rows[0]

async def genre_autocomplete(interaction: discord.Interaction, current: str):
    try:
        genres = await bot.api.list_genres()
    except APIError:
        return []
    current = current.lower()
    return [
        app_commands.Choice(name=g["name"], value=g["name"])
        for g in genres
        if current in g["name"].lower()
    ][:25]


def blurb(text: Optional[str], limit: int = 110) -> str:
    if not text:
        return ""
    text = text.strip()
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "..."


@bot.tree.command(name="recommend", description="Get 10 movie recommendations in a genre")
@app_commands.describe(genre="Pick a genre")
@app_commands.autocomplete(genre=genre_autocomplete)
@app_commands.guild_only()
async def recommend_cmd(interaction: discord.Interaction, genre: str):
    await interaction.response.defer()
    result = await bot.api.get_recommendations(
        genre, str(interaction.guild_id), str(interaction.user.id)
    )
    movies = result["movies"]
    embed = discord.Embed(color=discord.Color.green())
    if not movies:
        embed.title = f"No new {result['genre']} movies"
        embed.description = (
            "I could not find any I have not already suggested for you. "
            "You may have rated or saved them all, so try another genre."
        )
    else:
        embed.title = f"{len(movies)} {result['genre']} movies to try"
        lines = []
        for i, m in enumerate(movies, 1):
            score = f", {m['tmdb_score']}/10 on TMDB" if m.get("tmdb_score") else ""
            line = f"{i}. **{label(m)}**{score}"
            if m.get("overview"):
                line += f"\n> {blurb(m['overview'])}"
            lines.append(line)
        embed.description = "\n".join(lines)
    embed.set_footer(
        text="Skips movies you have rated or saved. Use /info for details or /watchlist add to save one. Data from TMDB."
    )
    await interaction.followup.send(embed=embed)

# --------------------------------------------------- watchlist (private)
# Every watchlist reply is ephemeral, so only the member who ran the command can see it.
watchlist = app_commands.Group(
    name="watchlist", description="Your private movie watchlist", guild_only=True
)


async def my_watchlist_autocomplete(interaction: discord.Interaction, current: str):
    """Suggest movies from the member's own watchlist (no TMDB call needed)."""
    try:
        rows = await bot.api.list_watchlist(
            str(interaction.guild_id), str(interaction.user.id), limit=100
        )
    except APIError:
        return []
    current = current.lower()
    return [
        app_commands.Choice(name=label(r)[:100], value=f"tmdb:{r['tmdb_id']}")
        for r in rows
        if current in r["title"].lower()
    ][:25]


async def find_my_watchlist_entry(interaction: discord.Interaction, title: str) -> dict:
    tmdb_id = await resolve_title(title)
    rows = await bot.api.list_watchlist(
        str(interaction.guild_id), str(interaction.user.id), tmdb_id=tmdb_id, limit=1
    )
    if not rows:
        raise APIError(404, "That movie is not on your watchlist. Add it with `/watchlist add`.")
    return rows[0]


def watch_embed(entry: dict, heading: str, extra: str = "") -> discord.Embed:
    lines = []
    if entry.get("note"):
        lines.append(f"Note: {entry['note']}")
    if extra:
        lines.append(extra)
    embed = discord.Embed(
        title=f"{heading}: {label(entry)}",
        description="\n".join(lines) or None,
        color=discord.Color.teal(),
    )
    if entry.get("poster_url"):
        embed.set_thumbnail(url=entry["poster_url"])
    embed.set_footer(text="Only you can see this.")
    return embed


@watchlist.command(name="add", description="Save a movie to your watchlist")
@app_commands.describe(title="Start typing a movie title", note="Optional note, like who recommended it")
@app_commands.autocomplete(title=title_autocomplete)
async def watchlist_add(
    interaction: discord.Interaction,
    title: str,
    note: Optional[app_commands.Range[str, 1, 500]] = None,
):
    await interaction.response.defer(ephemeral=True)
    tmdb_id = await resolve_title(title)
    entry = await bot.api.create_watchlist(
        guild_id=str(interaction.guild_id),
        discord_id=str(interaction.user.id),
        username=interaction.user.display_name,
        tmdb_id=tmdb_id,
        note=note,
    )
    await interaction.followup.send(embed=watch_embed(entry, "Added to your watchlist"), ephemeral=True)


@watchlist.command(name="view", description="See your saved movies, unwatched first")
@app_commands.describe(status="Show only unwatched or only watched movies")
@app_commands.choices(
    status=[
        app_commands.Choice(name="Unwatched", value="unwatched"),
        app_commands.Choice(name="Watched", value="watched"),
    ]
)
async def watchlist_view(interaction: discord.Interaction, status: Optional[str] = None):
    await interaction.response.defer(ephemeral=True)
    flag = None if status is None else (status == "watched")
    rows = await bot.api.list_watchlist(
        str(interaction.guild_id), str(interaction.user.id), watched=flag, limit=50
    )

    def line(r: dict) -> str:
        text = f"- **{label(r)}**"
        if r.get("note"):
            note = r["note"]
            text += f": {note[:80]}{'...' if len(note) > 80 else ''}"
        return text

    embed = discord.Embed(title="Your watchlist", color=discord.Color.teal())
    if not rows:
        embed.description = (
            "Nothing here yet."
            if status
            else "Your watchlist is empty. Add a movie with `/watchlist add`."
        )
    else:
        todo = [line(r) for r in rows if not r["watched"]]
        done = [line(r) for r in rows if r["watched"]]
        parts = []
        if todo:
            parts.append("**To watch**\n" + "\n".join(todo))
        if done:
            parts.append("**Watched**\n" + "\n".join(done))
        embed.description = "\n\n".join(parts)[:4000]
    embed.set_footer(text="Only you can see this.")
    await interaction.followup.send(embed=embed, ephemeral=True)


@watchlist.command(name="watched", description="Mark a movie on your watchlist as watched")
@app_commands.describe(title="A movie from your watchlist")
@app_commands.autocomplete(title=my_watchlist_autocomplete)
async def watchlist_watched(interaction: discord.Interaction, title: str):
    await interaction.response.defer(ephemeral=True)
    entry = await find_my_watchlist_entry(interaction, title)
    if entry["watched"]:
        raise APIError(400, f"You already marked **{label(entry)}** as watched.")
    updated = await bot.api.update_watchlist(
        entry["id"], discord_id=str(interaction.user.id), watched=True
    )
    await interaction.followup.send(
        embed=watch_embed(updated, "Marked as watched", "Rate it with `/rate`."), ephemeral=True
    )


@watchlist.command(name="note", description="Add, change, or clear the note on a saved movie")
@app_commands.describe(title="A movie from your watchlist", note="Your note (leave blank to clear it)")
@app_commands.autocomplete(title=my_watchlist_autocomplete)
async def watchlist_note(
    interaction: discord.Interaction,
    title: str,
    note: Optional[app_commands.Range[str, 1, 500]] = None,
):
    await interaction.response.defer(ephemeral=True)
    entry = await find_my_watchlist_entry(interaction, title)
    updated = await bot.api.update_watchlist(
        entry["id"], discord_id=str(interaction.user.id), note=note
    )
    heading = "Note updated" if note else "Note cleared"
    await interaction.followup.send(embed=watch_embed(updated, heading), ephemeral=True)


@watchlist.command(name="remove", description="Remove a movie from your watchlist")
@app_commands.describe(title="A movie from your watchlist")
@app_commands.autocomplete(title=my_watchlist_autocomplete)
async def watchlist_remove(interaction: discord.Interaction, title: str):
    await interaction.response.defer(ephemeral=True)
    entry = await find_my_watchlist_entry(interaction, title)
    await bot.api.delete_watchlist(entry["id"], str(interaction.user.id))
    await interaction.followup.send(
        f"Removed **{label(entry)}** from your watchlist.", ephemeral=True
    )


bot.tree.add_command(watchlist)

@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    original = getattr(error, "original", error)
    if isinstance(original, APIError):
        message = original.detail
    else:
        log.exception("Unhandled command error", exc_info=error)
        message = "Something went wrong on my end. Please try again."
    if interaction.response.is_done():
        await interaction.followup.send(message, ephemeral=True)
    else:
        await interaction.response.send_message(message, ephemeral=True)


def main() -> None:
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise SystemExit("DISCORD_TOKEN is not set. Copy .env.example to .env and fill it in.")
    discord.utils.setup_logging(level=logging.INFO)
    bot.run(token, log_handler=None)


if __name__ == "__main__":
    main()
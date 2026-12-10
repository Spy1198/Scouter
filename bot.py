"""Discord /scout bot.

/teams runs the same job (or reuses a recent /scout result) and answers with the Team Finder sheet as images.
The guild-scoped /scout command checks the allow-list, validates the input, defers, waits its turn
(one scout at a time), runs scout.py through scout_runner, uploads the workbook to Drive (drive_upload),
reports the outcome and posts a sheet select menu (sheet_menu / sheet_render) for PNG previews.
"""

import asyncio
import logging
import os
import sys
import tempfile
import time
from datetime import date, timedelta
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

import discord
from discord import app_commands

from bot_config import (BotConfig, ConfigError, ROLE_MATCH, check_subforums_file, configured_role_match, denial_message, has_scout_role, is_authorised, is_owner,
                        load_config)
import db_backup
from db import ScoutingDB
from drive_upload import retry_command, upload_to_drive
from result_cache import ResultCache
from scout_job import (PAUSE_BETWEEN_RUNS, PUBLISHABLE_PROBLEMS, STOP_FILE, JobState, auto_chunk_limit, format_progress,
                       format_wait, is_publishable, limit_label_for, run_job)
import scout_turns
from scout_runner import DEFAULT_DB, DEFAULT_TIMEOUT, SCOUT_DIR, RunResult, choose_tier, run_scout
from sheet_menu import MAX_FILES_PER_MESSAGE, describe_pages, make_sheet_menu
from sheet_render import TEAM_FINDER, RenderError, SheetRenderer
from summary import summarize
from validation import (DEFAULT_FORMAT, DEFAULT_TIME_LIMIT, TIME_LIMITS, ScoutRequest, ValidationError,
                        time_limit_seconds, validate_player, validate_request)

logger = logging.getLogger("scout.bot")

NOT_AUTHORISED = "Not authorised."
ROLE_MAX_LIMIT_SECONDS = 60 * 60  # longest time limit a role member (non-owner) may pick
ROLE_LIMIT_MESSAGE = "Role members can pick a time limit of up to 1 hour."
NOT_YOUR_JOB = "You can only stop your own scout."
UNTIL_DONE_CAP = 8 * 60 * 60  # queue-estimate cap for an "Until done" job


def member_role_ids(interaction: Any, config: Optional[BotConfig] = None) -> Tuple[int, ...]:
    """Role IDs of the member who ran the command (guild interactions carry them; no Members intent needed). With the
    config, ROLE_MATCH is added when they hold the scout role configured for this server (by ID or name)."""
    roles = tuple(getattr(interaction.user, "roles", ()) or ())
    ids = tuple(r.id for r in roles)
    if config is not None and configured_role_match(config, getattr(interaction, "guild_id", None), roles):
        ids += (ROLE_MATCH,)
    return ids


def guild_label(interaction: Any) -> str:
    """The server's name for the log (one line, short)."""
    name = getattr(getattr(interaction, "guild", None), "name", None) or f"guild {getattr(interaction, 'guild_id', '?')}"
    return " ".join(str(name).split())[:60]


def explain_denial(text: str, config: BotConfig, guild_id: Optional[int]) -> str:
    """NOT_AUTHORISED says which role opens the commands in this server."""
    return denial_message(config, guild_id, NOT_AUTHORISED) if text == NOT_AUTHORISED and guild_id is not None else text


def handle_scout_request(
    user_id: int,
    config: BotConfig,
    *,
    player: Optional[str],
    format: Optional[str] = None,
    tour: Optional[str] = None,
    since: Optional[str] = None,
    format_filter: bool = False,
    entries: Sequence[Dict[str, Any]] = (),
    today: Optional[date] = None,
    time_limit: Optional[str] = None,
    role_ids: Sequence[int] = (),
    alts: Optional[str] = None,
    probable: bool = False,
) -> Tuple[bool, str, Optional[ScoutRequest]]:
    """Allow-list (or the scout role) first, then validation. Returns (ok, ephemeral message, request or None)."""
    if not is_authorised(user_id, config, role_ids):
        return False, NOT_AUTHORISED, None
    try:
        request = validate_request(
            player, format=format, since=since, tour=tour,
            format_filter=format_filter, entries=entries, today=today, time_limit=time_limit, alts=alts,
            include_probable=probable,
        )
    except ValidationError as e:
        return False, f"Invalid input: {e}", None
    if not is_owner(user_id, config):
        seconds = time_limit_seconds(request.time_limit)
        if seconds is None or seconds > ROLE_MAX_LIMIT_SECONDS:
            return False, ROLE_LIMIT_MESSAGE, None
    scope = "all subforums" if request.tour is None else f"{len(request.tour)} subforum(s)"
    message = (
        f"Skeleton only, nothing was run. Accepted: `{request.player}` [{request.format}] "
        f"since {request.since}, {scope}, format filter {'on' if request.format_filter else 'off'}."
    )
    return True, message, request


def handle_alt_remove(
    user_id: int,
    config: BotConfig,
    *,
    player: Optional[str],
    alt: Optional[str],
    db_path: str = os.path.join(SCOUT_DIR, DEFAULT_DB),
) -> str:
    """/scout-alt-remove: owners only, validate both names, tombstone the bot_alts row. Returns the ephemeral text."""
    if not is_owner(user_id, config):
        return NOT_AUTHORISED
    try:
        p = validate_player(player)
        a = validate_player(alt)
    except ValidationError as e:
        return f"Invalid input: {e}"
    try:
        outcome = ScoutingDB(db_path).remove_bot_alt_by_name(p, a)
    except Exception:
        logger.exception("alt remove failed")
        return "Could not remove the alt (database error)."
    if outcome == "removed":
        return f"Removed `{a}` from `{p}`'s auto-found alts. It will not be re-added."
    if outcome == "already_removed":
        return f"`{a}` was already removed for `{p}`."
    return f"Not found: no auto-found alt `{a}` for `{p}`."


def handle_status(user_id: int, config: BotConfig, state: Optional[JobState], waiting: int = 0,
                  clock: Callable[[], float] = time.monotonic, role_ids: Sequence[int] = ()) -> str:
    """/scout-status: allow-list or scout role, then the live counters of the running job (ephemeral text)."""
    if not is_authorised(user_id, config, role_ids):
        return NOT_AUTHORISED
    if state is None:
        return "No scout is running right now."
    text = format_progress(state, clock())
    if waiting:
        text += f"\n{waiting} job(s) waiting."
    return text[:CHANNEL_MESSAGE_LIMIT_STATUS]


def handle_stop(user_id: int, config: BotConfig, running: bool, stop_file: str = STOP_FILE, *,
                role_ids: Sequence[int] = (), job_user_id: Optional[int] = None) -> str:
    """/scout-stop: owners stop any job; role members only their own (ephemeral text)."""
    owner = is_owner(user_id, config)
    if not owner and not has_scout_role(config, role_ids):
        return NOT_AUTHORISED
    if not running:
        return "No scout is running right now."
    if not owner and job_user_id != user_id:
        return NOT_YOUR_JOB
    try:
        with open(stop_file, "a", encoding="utf-8"):
            pass
    except OSError:
        logger.exception("could not create the stop file")
        return "Could not create the stop file."
    return "Stop requested. The job stops after the current run and posts what it has from the cache."


CHANNEL_MESSAGE_LIMIT_STATUS = 1900


def bot_alts_line(config: BotConfig) -> str:
    return f"bot alts: {'on' if config.bot_alts else 'off'}"


def crawl_options_line(config: BotConfig) -> str:
    return (f"skip off-format subforums: {'on' if config.skip_offformat else 'off'}, "
            f"replay workers: {config.replay_workers}, "
            f"pairing first: {'on' if config.pairing_first else 'off'}")


RUN_TIMEOUT = DEFAULT_TIMEOUT  # 840 s: the runner kills scout.py after this
BACKSTOP_GRACE = 30  # extra seconds before the handler cancels a runner that itself hangs (840 + 30 < 900)
LONG_JOB_NOTICE = 20 * 60  # only tell queued users about the wait when the running job has longer than this
RATE_LIMITED_MESSAGE = "Smogon rate-limited the crawler. Try again later."


def timeout_message(player: str, seconds: float) -> str:
    return (f"Scout for `{player}` timed out after {int(seconds // 60)} minutes and was stopped, so the run was partial. "
            "Nothing was uploaded. Re-running continues from the pages already cached.")


def failure_message(result: RunResult, player: str) -> str:
    """User-facing text for a run that must not be published. Never includes the raw subprocess output."""
    problems = set(result.problems)
    if "timeout" in problems:
        return timeout_message(player, RUN_TIMEOUT)
    if "rate_limited" in problems:
        return RATE_LIMITED_MESSAGE + " (HTTP 403/429 several times in a row.)"
    if "pow_gate" in problems:
        return "Smogon's anti-bot challenge blocked the crawler (proof-of-work not cleared). Try again later."
    if "skipped_fetch" in problems:
        return ("Replay logs were not fetched (too many missing for the cap), so the report would be "
                "incomplete and was not posted. Try again.")
    return (f"Scout for `{player}` failed (job {result.job_id}, exit code {result.exit_code}). "
            "Nothing was uploaded.")


TOKEN_SWITCH_AFTER = timedelta(minutes=14)  # Discord interaction tokens last 15 minutes
CHANNEL_MESSAGE_LIMIT = 2000
_utcnow = discord.utils.utcnow  # module-level hook so tests can control the clock


class InteractionResponder:
    """Adapts a discord.Interaction to the small interface ScoutService needs (and tests fake).

    A public defer is used, so the first message (status) edits the 'thinking' placeholder; later
    followups can be ephemeral ('whisper') or public ('post').
    """

    def __init__(self, interaction: discord.Interaction):
        self._interaction = interaction
        self._no_mentions = discord.AllowedMentions.none()
        self._channel_mentioned = False

    async def _safely(self, coro: Awaitable[Any]) -> Any:
        """Await a Discord call; returns its result, or None after logging an HTTP error."""
        try:
            return await coro
        except discord.HTTPException as e:
            logger.warning("discord call failed: %s", type(e).__name__)
            return None

    def _token_expired(self) -> bool:
        try:
            return _utcnow() - self._interaction.created_at >= TOKEN_SWITCH_AFTER
        except (TypeError, AttributeError):
            return False  # unknown age: keep using the interaction, as before

    async def _channel_send(self, text: str, view: Any = None, mention: bool = True) -> Any:
        """Late messages go to the channel, pinging only the requester (first message only)."""
        i = self._interaction
        if mention and not self._channel_mentioned:
            text = f"<@{i.user.id}> {text}"
            self._channel_mentioned = True
        channel = i.channel or i.client.get_partial_messageable(i.channel_id, guild_id=i.guild_id)
        extra = {"view": view} if view is not None else {}
        return await self._safely(channel.send(
            text[:CHANNEL_MESSAGE_LIMIT],
            allowed_mentions=discord.AllowedMentions(everyone=False, roles=False,
                                                     users=[discord.Object(id=i.user.id)]),
            **extra,
        ))

    async def reject(self, text: str) -> None:
        """Ephemeral answer before any defer (not authorised / invalid input)."""
        await self._safely(self._interaction.response.send_message(
            text, ephemeral=True, allowed_mentions=self._no_mentions))

    async def defer(self) -> None:
        await self._interaction.response.defer(thinking=True)

    async def status(self, text: str) -> None:
        if self._token_expired():
            await self._channel_send(text)
            return
        await self._safely(self._interaction.edit_original_response(
            content=text, allowed_mentions=self._no_mentions))

    async def post(self, text: str) -> None:
        if self._token_expired():
            await self._channel_send(text)
            return
        await self._safely(self._interaction.followup.send(text, allowed_mentions=self._no_mentions))

    async def post_view(self, text: str, view: Any) -> Any:
        """Post a message carrying a view (the sheet menu). The view keeps the message so it can grey itself out."""
        if self._token_expired():
            message = await self._channel_send(text, view=view)
        else:
            message = await self._safely(self._interaction.followup.send(
                text, view=view, wait=True, allowed_mentions=self._no_mentions))
        if message is not None:
            view.message = message
        return message

    async def notify(self, text: str) -> None:
        """Ping the requester (only them) when a long job is over."""
        self._channel_mentioned = False
        await self._channel_send(text)

    async def post_file(self, text: str, path: str) -> None:
        """Attach a local file (small xlsx fallback when the Drive link is not available)."""
        try:
            f = discord.File(path)
        except OSError:
            await self.post(text)
            return
        i = self._interaction
        if self._token_expired():
            channel = i.channel or i.client.get_partial_messageable(i.channel_id, guild_id=i.guild_id)
            await self._safely(channel.send(text[:CHANNEL_MESSAGE_LIMIT], file=f, allowed_mentions=self._no_mentions))
        else:
            await self._safely(i.followup.send(text, file=f, allowed_mentions=self._no_mentions))

    async def post_images(self, text: str, paths: Sequence[str]) -> None:
        """One message with up to ten attached pictures."""
        files = [discord.File(p) for p in paths]
        i = self._interaction
        try:
            if self._token_expired():
                channel = i.channel or i.client.get_partial_messageable(i.channel_id, guild_id=i.guild_id)
                await self._safely(channel.send(text[:CHANNEL_MESSAGE_LIMIT], files=files,
                                                allowed_mentions=self._no_mentions))
            else:
                await self._safely(i.followup.send(text[:CHANNEL_MESSAGE_LIMIT], files=files,
                                                   allowed_mentions=self._no_mentions))
        finally:
            for f in files:
                f.close()

    async def progress_post(self, text: str) -> Any:
        """The live progress message always goes to the channel (the interaction token expires after ~15 min)."""
        return await self._channel_send(text, mention=False)

    async def progress_edit(self, message: Any, text: str) -> None:
        await self._safely(message.edit(content=text[:CHANNEL_MESSAGE_LIMIT]))

    async def progress_delete(self, message: Any) -> None:
        """Delete the progress message; if that fails, turn it into a short 'finished' note."""
        try:
            await message.delete()
        except discord.HTTPException:
            await self._safely(message.edit(content="Scout finished."))

    async def whisper(self, text: str) -> None:
        if self._token_expired():
            logger.warning("ephemeral message dropped: interaction expired")
            return
        await self._safely(self._interaction.followup.send(
            text, ephemeral=True, allowed_mentions=self._no_mentions))


class ProgressMessage:
    """Adapts a responder's progress_* methods to scout_job.Reporter: one message, edited, then removed."""

    def __init__(self, responder: Any):
        self._responder = responder
        self._message: Any = None
        self._last = ""

    async def start(self, text: str) -> None:
        self._last = text
        self._message = await self._responder.progress_post(text)

    async def update(self, text: str) -> None:
        if self._message is None or text == self._last:
            return
        self._last = text
        await self._responder.progress_edit(self._message, text)

    async def finish(self) -> None:
        if self._message is not None:
            message, self._message = self._message, None
            await self._responder.progress_delete(message)


class ScoutService:
    """One scout at a time: queue counter + Semaphore(1) + runner + reporting.

    The runner, summariser, uploader and menu builder are injected so tests need no subprocess, DB or network.
    `render_fn(xlsx_path)` returns the sheet select view to post under the report, or something falsy for none.
    """

    def __init__(
        self,
        config: BotConfig,
        entries: Sequence[Dict[str, Any]],
        *,
        run_fn: Callable[..., Awaitable[RunResult]] = run_scout,
        summarize_fn: Callable[[RunResult, str], str] = summarize,
        upload_fn: Callable[[str], Awaitable[Optional[str]]] = upload_to_drive,
        render_fn: Optional[Callable[[str], Awaitable[Any]]] = None,
        renderer: Optional[SheetRenderer] = None,
        db_path: str = os.path.join(SCOUT_DIR, DEFAULT_DB),
        run_timeout: float = RUN_TIMEOUT,
        backstop_grace: float = BACKSTOP_GRACE,
        stop_file: str = STOP_FILE,
        pause: float = PAUSE_BETWEEN_RUNS,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        progress_interval: float = 30,
        backup_fn: Optional[Callable[[str], Any]] = None,
        first_tier_fn: Callable[[str], str] = choose_tier,
        result_cache: Optional[ResultCache] = None,
        turns: Optional[Any] = None,
    ):
        self.config = config
        self.turns = turns  # scout_turns.Turns: lets terminal scouts (scout_loop.py) and Discord jobs take turns
        self.entries = list(entries)
        self.results = result_cache or ResultCache(os.path.join(SCOUT_DIR, "output"))
        self.run_fn = run_fn
        self.summarize_fn = summarize_fn
        self.upload_fn = upload_fn
        self.renderer = renderer or SheetRenderer()
        self.render_fn = render_fn or self._build_menu
        self.db_path = db_path
        self.run_timeout = run_timeout
        self.backstop_grace = backstop_grace
        self.stop_file, self.pause, self.sleep, self.clock = stop_file, pause, sleep, clock
        self.progress_interval = progress_interval
        self.job_deadline: Optional[float] = None  # clock() time the running job must be over by
        self.current_state: Optional[JobState] = None  # live state of the running job (/scout-status)
        self.backup_fn = backup_fn or self._default_backup
        self.first_tier_fn = first_tier_fn  # "cold"/"cached": a cold player with the default limit runs as chunked work
        self.semaphore = asyncio.Semaphore(1)
        self.waiting = 0  # jobs registered and not yet running
        self.current_user_id: Optional[int] = None  # who started the running job (/scout-stop, sheet menu)
        self.active_users: set = set()  # non-owners with a job running or queued (one each)
        self.cooldown_until: Dict[int, float] = {}  # non-owner id -> clock() time they may scout again
        self._queue: List[Tuple[object, float]] = []  # (ticket, longest the job may run) in line order
        self._turn_state()

    def _turn_state(self) -> None:
        """Tells terminal scouts whether a Discord job is running or waiting (they never start one then)."""
        if self.turns is not None:
            try:
                self.turns.bot_set(self.current_user_id is not None, self.waiting)
            except OSError:
                logger.warning("could not write the scout turn file")

    async def _wait_for_terminal(self, responder: Any) -> None:
        """A scout started from the terminal finishes first; this job starts the moment it ends."""
        told = False
        while self.turns is not None and self.turns.terminal_running():
            if not told:
                told = True
                await responder.status("A scout started from the terminal is running. Yours starts as soon as it ends.")
            await self.sleep(5)

    def _default_backup(self, db_path: str) -> Any:
        if not os.path.isfile(db_path):
            return None  # nothing to back up
        return db_backup.backup_db(db_path, os.path.join(SCOUT_DIR, "backups"))

    def _limit_rejection(self, user_id: int) -> Optional[str]:
        """Role-member limits (owners are exempt): one job each, a cooldown after a finished job, a bounded queue."""
        if user_id in self.active_users:
            return "You already have a scout running or queued. Wait for it to finish."
        until = self.cooldown_until.get(user_id)
        if until is not None:
            left = until - self.clock()
            if left > 0:
                return f"You can scout again in {max(1, -(-int(left) // 60))} min."
            del self.cooldown_until[user_id]
        if self.waiting >= self.config.max_queue:
            return f"The queue is full ({self.waiting} waiting). Try again later."
        return None

    def _wait_estimate(self, ahead: int) -> Optional[float]:
        """Upper bound in seconds: what is left of the running job plus the time limits of the jobs ahead."""
        total = sum(cap for _, cap in self._queue[:ahead])
        if self.job_deadline is not None:
            total += max(0.0, self.job_deadline - self.clock())
        elif not total:
            return None
        return total

    async def handle(
        self,
        user_id: int,
        responder: Any,
        *,
        player: Optional[str],
        format: Optional[str] = None,
        tour: Optional[str] = None,
        since: Optional[str] = None,
        format_filter: bool = False,
        time_limit: Optional[str] = None,
        role_ids: Sequence[int] = (),
        teams_only: bool = False,
        alts: Optional[str] = None,
        probable: bool = False,
        guild_id: Optional[int] = None,
        guild_name: str = "",
    ) -> None:
        # 1. allow-list or role, then validation (both answered ephemerally, before any defer)
        ok, message, request = handle_scout_request(
            user_id, self.config, player=player, format=format, tour=tour, since=since,
            format_filter=format_filter, entries=self.entries, time_limit=time_limit, role_ids=role_ids, alts=alts,
            probable=probable,
        )
        logger.info("scout request guild=%s user_id=%s accepted=%s", guild_name or "-", user_id, ok)
        if not ok:
            await responder.reject(explain_denial(message, self.config, guild_id))
            return
        owner = is_owner(user_id, self.config)
        cached = self.results.get(request) if teams_only else None
        if not owner:
            # a reused report starts no scout: only "one at a time" applies to it, not the cooldown or the queue
            if cached:
                refusal = ("You already have a scout running or queued. Wait for it to finish."
                           if user_id in self.active_users else None)
            else:
                refusal = self._limit_rejection(user_id)
            if refusal:
                await responder.reject(refusal)
                return
            self.active_users.add(user_id)  # registered before the first await: no second job can slip in
        try:
            if cached:
                await self._reply_cached(request, responder, cached)
            else:
                await self._handle_accepted(user_id, owner, request, responder, teams_only)
        finally:
            self.active_users.discard(user_id)

    async def _reply_cached(self, request: ScoutRequest, responder: Any, cached: Dict[str, Any]) -> None:
        await responder.defer()
        age = int(cached["age"] // 60)
        ago = f"{age} min" if age < 120 else f"{age // 60} h"
        await responder.status(f"{self._teams_heading(request)}\nFrom the report made {ago} ago (not re-run).")
        await self._deliver_teams(cached["xlsx"], responder, cached["link"])

    @staticmethod
    def _teams_heading(request: ScoutRequest) -> str:
        alts = f", manual alts: {', '.join(f'`{a}`' for a in request.alts)}" if request.alts else ""
        if request.include_probable:
            alts += ", probable alts counted"
        return f"Teams of `{request.player}` [{request.format}] since {request.since}{alts}"

    async def _handle_accepted(self, user_id: int, owner: bool, request: ScoutRequest, responder: Any,
                               teams_only: bool = False) -> None:
        # 2. take our place in line BEFORE the first await: the queue-full and one-job checks in handle() run just before
        #    this with no await in between, so concurrent requests cannot all slip past the cap while Discord is
        #    still acknowledging the first of them.
        self.waiting += 1
        self._turn_state()
        ticket = object()
        cap = self._effective_limit(request)
        self._queue.append((ticket, float(cap if cap is not None else UNTIL_DONE_CAP)))
        position = self.waiting if (self.semaphore.locked() or self.waiting > 1) else 0
        ahead = position - 1
        try:
            # 3. acknowledge within Discord's 3-second limit, then wait for our turn (position 1 = first job waiting
            #    behind the running one).
            await responder.defer()
            if position:
                text = f"You are #{position} in line."
                estimate = self._wait_estimate(ahead)
                if estimate:
                    text += f" Estimated wait: {format_wait(estimate)}."
                await responder.status(text)
            await self.semaphore.acquire()
        finally:
            self.waiting -= 1
            self._queue = [q for q in self._queue if q[0] is not ticket]

        # 4. run, always releasing the semaphore
        self.current_user_id = user_id
        self._turn_state()
        try:
            await self._wait_for_terminal(responder)
            limit = self._effective_limit(request)  # a cold player on the default limit becomes 30 min of chunks
            if limit is not None and limit <= DEFAULT_TIMEOUT + 60:
                await responder.status(f"Running scout for `{request.player}`. This can take several minutes.")
            else:
                until = ("until done (up to 8 hours)" if limit is None
                         else f"for up to {limit_label_for(limit, request.time_limit)}")
                cold_note = (" `%s` has no cached data yet, so the default 15 minutes were extended to run in chunks."
                             % request.player if limit != time_limit_seconds(request.time_limit) else "")
                await responder.status(f"Running scout for `{request.player}` {until}. "
                                       f"It continues automatically; progress is posted below.{cold_note}")
            if limit is None or limit > DEFAULT_TIMEOUT + 60:  # long job: back up the database first
                try:
                    await asyncio.get_running_loop().run_in_executor(None, self.backup_fn, self.db_path)
                except db_backup.BackupError as e:
                    logger.warning("scout not started: backup refused: %s", e)
                    await responder.status(f"Scout for `{request.player}` was not started: {e}.")
                    return
                except Exception:
                    logger.exception("backup failed")
                    await responder.status(f"Scout for `{request.player}` was not started: the database backup failed.")
                    return
            completed = await self._run_and_report(request, responder, user_id, limit, teams_only)
            if completed and not owner and self.config.cooldown_seconds > 0:
                self.cooldown_until[user_id] = self.clock() + self.config.cooldown_seconds
        finally:
            self.current_user_id = None
            self._turn_state()
            self.semaphore.release()

    def _effective_limit(self, request: ScoutRequest) -> Optional[int]:
        return auto_chunk_limit(time_limit_seconds(request.time_limit), request.player, self.first_tier_fn)

    async def _run_and_report(self, request: ScoutRequest, responder: Any, user_id: Optional[int] = None,
                              limit: Optional[int] = None, teams_only: bool = False) -> bool:
        """Runs the job and reports it. True only when it finished and a report was published (starts the cooldown)."""
        def hook(state: JobState) -> None:
            self.job_deadline = state.deadline
            self.current_state = state

        run_kwargs: Dict[str, Any] = {}  # the off paths pass nothing extra to the runner
        if self.config.skip_offformat:
            run_kwargs["skip_offformat"] = True
        if self.config.replay_workers > 1:
            run_kwargs["replay_workers"] = self.config.replay_workers
        if self.config.pairing_first:
            run_kwargs["pairing_first"] = True
        if self.config.adaptive_rate:  # env vars (not CLI flags) for the crawler; the runner allow-lists them
            child_env = {"SCOUT_ADAPTIVE_RATE": "1"}
            if self.config.smogon_max_rps is not None:
                child_env["SCOUT_SMOGON_MAX_RPS"] = repr(self.config.smogon_max_rps)
            run_kwargs["child_env"] = child_env

        try:
            # run_job calls the runner once per run; each call has its own backstop (timeout + grace) that
            # cancels a hung runner (which also kills the process).
            outcome = await run_job(
                request, self.run_fn,
                limit_seconds=limit if limit is not None else self._effective_limit(request),
                first_tier_fn=self.first_tier_fn,
                run_timeout=self.run_timeout, backstop_grace=self.backstop_grace,
                bot_alts=self.config.bot_alts, clock=self.clock, sleep=self.sleep,
                stop_file=self.stop_file, pause=self.pause,
                reporter=ProgressMessage(responder), interval=self.progress_interval, state_hook=hook,
                run_kwargs=run_kwargs,
            )
        except Exception:
            logger.exception("scout runner crashed")
            await responder.status(f"Scout for `{request.player}` failed unexpectedly. Nothing was uploaded.")
            return False
        finally:
            self.job_deadline = None
            self.current_state = None

        published = await self._report(request, responder, outcome, teams_only)
        if outcome.multi and hasattr(responder, "notify"):
            await responder.notify(f"Scout for `{request.player}` is finished.")
        return bool(published) and outcome.stop_reason != "stopped"

    async def _report(self, request: ScoutRequest, responder: Any, outcome: Any, teams_only: bool = False) -> bool:
        result = outcome.result
        if not is_publishable(result):
            logger.info("scout job %s not published: %s", result.job_id, result.problems)
            if outcome.backstop_timeout and "timeout" in result.problems and not outcome.multi:
                await responder.status(timeout_message(request.player, self.run_timeout))
            else:
                text = failure_message(result, request.player)
                if outcome.multi:
                    text = (text + "\n" + "\n".join(outcome.notes()))[:CHANNEL_MESSAGE_LIMIT]
                await responder.status(text)
            return False

        reusable = result.clean and outcome.stop_reason == "done"
        if teams_only:
            await responder.status("\n".join([self._teams_heading(request)] + outcome.notes())[:CHANNEL_MESSAGE_LIMIT])
            link = await self._deliver_teams(result.xlsx_path, responder)
            if reusable:
                self.results.put(request, result.xlsx_path, link)
            return True

        try:
            text = self.summarize_fn(result, self.db_path)
        except ValueError:
            logger.warning("summary failed for job %s", result.job_id)
            await responder.status(f"Scout for `{request.player}` finished, but its report could not be summarised.")
            await responder.whisper(
                f"Internal error: the run's results could not be read (job {result.job_id}). "
                "Nothing was uploaded."
            )
            return False

        notes = outcome.notes()
        if notes:
            extra = "\n".join(notes)
            text = text[: CHANNEL_MESSAGE_LIMIT - len(extra) - 1] + "\n" + extra
        await responder.status(text)
        link = await self._deliver_files(result, responder)
        if reusable:
            self.results.put(request, result.xlsx_path, link)
        return True

    def _start_upload(self, xlsx_path: str) -> "asyncio.Future[Optional[str]]":
        """Starts the Drive upload in the background: what the reply shows first never waits on it."""
        async def go() -> Optional[str]:
            try:
                return await self.upload_fn(xlsx_path)  # None means "not uploaded"
            except Exception:
                logger.warning("upload failed")
                return None
        return asyncio.ensure_future(go())

    async def _deliver_teams(self, xlsx_path: str, responder: Any, link: Optional[str] = None) -> Optional[str]:
        """The Team Finder sheet as images, then the Excel link once its upload is done. Returns the link."""
        pending = None if link else self._start_upload(xlsx_path)
        try:
            try:
                with tempfile.TemporaryDirectory(prefix="scout_png_") as out_dir:
                    rendered = await self.renderer.render(xlsx_path, TEAM_FINDER, out_dir)
                    header, paths = describe_pages(TEAM_FINDER, rendered)
                    if not paths:
                        await responder.post(header)
                    for start in range(0, len(paths), MAX_FILES_PER_MESSAGE):
                        await responder.post_images(header if start == 0 else f"**{TEAM_FINDER}** (continued)",
                                                    paths[start:start + MAX_FILES_PER_MESSAGE])
            except RenderError as e:
                await responder.post(f"Could not show the teams as images: {e}")
            except Exception:
                logger.exception("team images failed")
                await responder.post("Could not show the teams as images (unexpected error).")
            return await self._send_excel(xlsx_path, responder, link, pending)
        finally:
            if pending is not None and not pending.done():
                pending.cancel()

    async def _send_excel(self, xlsx_path: str, responder: Any, link: Optional[str] = None,
                          pending: Optional[Any] = None) -> Optional[str]:
        """Posts the Drive link (uploading first unless one is known or already running), or the file path and the
        command to retry by hand. Returns the link."""
        filename = os.path.basename(xlsx_path)
        if not link:
            link = await (pending if pending is not None else self._start_upload(xlsx_path))
        if link:
            await responder.post(f"Excel report: {link}")
        else:
            where = f"`output/{filename}`"
            retry = f"`{retry_command('output/' + filename)}`"
            limit = self.config.attach_max_mb * 1024 * 1024
            try:
                small = os.path.getsize(xlsx_path) <= limit
            except OSError:
                small = False
            if small and hasattr(responder, "post_file"):
                await responder.post_file(
                    f"The Drive upload failed, so the Excel report is attached. File: {where}. To retry: {retry}",
                    xlsx_path)
            else:
                await responder.post(f"The Excel report was not uploaded; the file stays on the host at {where}. "
                                     f"To retry: {retry}")
        return link

    async def _deliver_files(self, result: RunResult, responder: Any) -> Optional[str]:
        pending = self._start_upload(result.xlsx_path)
        try:
            try:
                view = await self.render_fn(result.xlsx_path)
                if view:
                    await responder.post_view("Pick sheets to view as images:", view)
            except Exception:
                logger.warning("sheet menu failed for job %s", result.job_id)
            return await self._send_excel(result.xlsx_path, responder, None, pending)
        finally:
            if not pending.done():
                pending.cancel()

    async def _build_menu(self, xlsx_path: str) -> Any:
        return make_sheet_menu(xlsx_path, renderer=self.renderer,
                               allowed_user_ids=self.config.allowed_user_ids, requester_id=self.current_user_id)


class ScoutBot(discord.Client):
    def __init__(self, config: BotConfig, entries: Sequence[Dict[str, Any]], turns: Optional[scout_turns.Turns] = None):
        super().__init__(intents=discord.Intents.default())
        self.config = config
        self.entries = list(entries)
        # turns: only the real bot (main) passes the shared scout_turns folder, so a test never writes the bot's file
        self.service = ScoutService(config, self.entries, turns=turns)
        self.tree = app_commands.CommandTree(self)
        guilds = [discord.Object(id=g) for g in sorted(config.guild_ids)]   # every allowed server gets the commands

        @self.tree.command(name="scout", description="Scout a player's tournament and ladder record", guilds=guilds)
        @app_commands.describe(
            player="Showdown or Smogon username",
            format=f"Format tier (default {DEFAULT_FORMAT})",
            tour="Comma-separated subforum IDs or names (default: all)",
            since="Start date YYYY-MM-DD (default: last 12 months)",
            format_filter="Only threads whose title matches the format (default: off)",
            time_limit="How long the scout may keep going on its own (default 15 min)",
            alts="Showdown names you know are this player's, comma-separated",
            probable="Also count probable (unconfirmed) alts (default: off)",
        )
        @app_commands.choices(time_limit=[app_commands.Choice(name=label, value=label) for label in TIME_LIMITS])
        async def scout_command(
            interaction: discord.Interaction,
            player: str,
            format: str = DEFAULT_FORMAT,
            tour: Optional[str] = None,
            since: Optional[str] = None,
            format_filter: bool = False,
            time_limit: str = DEFAULT_TIME_LIMIT,
            alts: Optional[str] = None,
            probable: bool = False,
        ):
            if await self._wrong_server(interaction):
                return
            await self.service.handle(
                interaction.user.id, InteractionResponder(interaction),
                probable=probable,
                player=player, format=format, tour=tour, since=since, format_filter=format_filter,
                time_limit=time_limit, role_ids=member_role_ids(interaction, self.config), alts=alts,
                guild_id=interaction.guild_id, guild_name=guild_label(interaction),
            )

        @self.tree.command(name="teams", description="A player's distinct teams (Team Finder) as images", guilds=guilds)
        @app_commands.describe(
            player="Showdown or Smogon username",
            format=f"Format tier (default {DEFAULT_FORMAT})",
            since="Start date YYYY-MM-DD (default: last 12 months)",
            alts="Showdown names you know are this player's, comma-separated",
            probable="Also count probable (unconfirmed) alts (default: off)",
        )
        async def teams_command(
            interaction: discord.Interaction,
            player: str,
            format: str = DEFAULT_FORMAT,
            since: Optional[str] = None,
            alts: Optional[str] = None,
            probable: bool = False,
        ):
            if await self._wrong_server(interaction):
                return
            await self.service.handle(
                interaction.user.id, InteractionResponder(interaction), player=player, format=format, since=since,
                alts=alts, probable=probable,
                time_limit=DEFAULT_TIME_LIMIT, role_ids=member_role_ids(interaction, self.config), teams_only=True,
                guild_id=interaction.guild_id, guild_name=guild_label(interaction),
            )

        @self.tree.command(name="scout-alt-remove", description="Remove an auto-found alt from a player", guilds=guilds)
        @app_commands.describe(player="Player the alt was found for", alt="Alt name to remove")
        async def alt_remove_command(interaction: discord.Interaction, player: str, alt: str):
            if await self._wrong_server(interaction):
                return
            text = handle_alt_remove(interaction.user.id, self.config, player=player, alt=alt,
                                     db_path=self.service.db_path)
            await InteractionResponder(interaction).reject(explain_denial(text, self.config, interaction.guild_id))

        @self.tree.command(name="scout-status", description="Show the running scout job", guilds=guilds)
        async def status_command(interaction: discord.Interaction):
            if await self._wrong_server(interaction):
                return
            text = handle_status(interaction.user.id, self.config, self.service.current_state,
                                 self.service.waiting, role_ids=member_role_ids(interaction, self.config))
            await InteractionResponder(interaction).reject(explain_denial(text, self.config, interaction.guild_id))

        @self.tree.command(name="scout-stop", description="Stop the running scout job after its current run", guilds=guilds)
        async def stop_command(interaction: discord.Interaction):
            if await self._wrong_server(interaction):
                return
            text = handle_stop(interaction.user.id, self.config, self.service.current_state is not None,
                               self.service.stop_file, role_ids=member_role_ids(interaction, self.config),
                               job_user_id=self.service.current_user_id)
            await InteractionResponder(interaction).reject(explain_denial(text, self.config, interaction.guild_id))

    async def _wrong_server(self, interaction: discord.Interaction) -> bool:
        """True (and answered) when the command comes from a server that is not in the allowed list."""
        if interaction.guild_id in self.config.guild_ids:
            return False
        logger.warning("command refused: server %s is not allowed", guild_label(interaction))
        await InteractionResponder(interaction).reject("This bot is not enabled in this server.")
        return True

    async def setup_hook(self) -> None:
        for gid in sorted(self.config.guild_ids):
            try:
                synced = await self.tree.sync(guild=discord.Object(id=gid))
            except discord.HTTPException as e:   # e.g. the bot has not been invited to that server yet
                logger.warning("could not sync commands for guild %s: %s (is the bot invited there?)", gid, type(e).__name__)
                continue
            logger.info("synced %d command(s) for guild %s", len(synced), gid)  # count only: no token


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    try:
        config = load_config()
        entries = check_subforums_file()
    except ConfigError as e:
        print(f"Startup check failed: {e}", file=sys.stderr)
        return 1
    logger.info(bot_alts_line(config))
    logger.info(crawl_options_line(config))
    bot = ScoutBot(config, entries, turns=scout_turns.Turns(os.path.join(SCOUT_DIR, "scout_turns")))
    bot.run(config.token, log_handler=None)  # we configured logging above; the token is never logged
    return 0


if __name__ == "__main__":
    sys.exit(main())

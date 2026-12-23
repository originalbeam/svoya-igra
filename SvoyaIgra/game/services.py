import asyncio
from datetime import timedelta
from weakref import WeakKeyDictionary

from asgiref.sync import async_to_sync
from channels.db import database_sync_to_async
from channels.layers import get_channel_layer
from django.conf import settings
from django.db import transaction
from django.db.models import F, Q
from django.db.models.functions import Now
from django.utils import timezone

from .models import Game, Team

HOST_GROUP = "game_hosts"
TEAMS_GROUP = "game_teams"

MIN_ROUND_POINTS = 1
MAX_ROUND_POINTS = 100000
DEFAULT_ROUND_POINTS = 100

_answer_locks: WeakKeyDictionary = WeakKeyDictionary()
_round_timer_tasks: WeakKeyDictionary = WeakKeyDictionary()


def team_group(team_id: int) -> str:
    return f"team_{team_id}"


def get_answer_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _answer_locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _answer_locks[loop] = lock
    return lock


def parse_round_points(raw_value, *, default=None):
    if raw_value is None or raw_value == "":
        return default
    if isinstance(raw_value, bool):
        return None
    try:
        value = int(str(raw_value).strip())
    except (TypeError, ValueError):
        return None
    if value < MIN_ROUND_POINTS or value > MAX_ROUND_POINTS:
        return None
    return value


def game_object() -> Game:
    game, _ = Game.objects.get_or_create(pk=1)
    return game


def build_game_state(*, include_teams: bool = False) -> dict:
    game_object()
    game = (
        Game.objects.select_related("winner")
        .prefetch_related("attempted_teams")
        .get(pk=1)
    )
    now = timezone.now()
    attempted_ids = list(game.attempted_teams.values_list("id", flat=True))
    total_teams = Team.objects.count()

    if (
        game.round_resolved
        and game.winner
        and game.answered_at
        and game.ends_at
    ):
        state = "correct"
        remaining = max(0, (game.ends_at - game.answered_at).total_seconds())
    elif game.answered_at and game.ends_at and game.winner:
        state = "answered"
        remaining = max(0, (game.ends_at - game.answered_at).total_seconds())
    elif not game.started_at or not game.ends_at:
        state = "waiting"
        remaining = settings.ROUND_DURATION
    elif game.ends_at <= now:
        state = "finished"
        remaining = 0
    else:
        state = "running"
        remaining = max(0, (game.ends_at - now).total_seconds())

    winner = None
    if game.winner:
        winner = {
            "id": game.winner.pk,
            "name": game.winner.name,
            "color": game.winner.color,
        }

    leaderboard = list(
        Team.objects.order_by("-score", "created_at").values(
            "id", "name", "color", "score"
        )
    )

    all_attempted = (
        state == "finished"
        and total_teams > 0
        and len(attempted_ids) >= total_teams
    )

    data = {
        "state": state,
        "round_number": game.round_number,
        "round_points": game.round_points,
        "remaining": remaining,
        "duration": settings.ROUND_DURATION,
        "winner": winner,
        "attempted_team_ids": attempted_ids,
        "all_attempted": all_attempted,
        "leaderboard": leaderboard,
    }

    if include_teams:
        data["teams"] = list(
            Team.objects.values("id", "name", "color", "members", "score")
        )

    return data


def start_round_db(points: int = DEFAULT_ROUND_POINTS) -> tuple[bool, int, float]:
    with transaction.atomic():
        game_object()
        can_start = (
            Q(started_at__isnull=True)
            | Q(ends_at__isnull=True)
            | Q(round_resolved=True)
            | Q(answered_at__isnull=True, ends_at__lte=Now())
        )
        updated = (
            Game.objects.filter(pk=1)
            .filter(can_start)
            .update(
                round_number=F("round_number") + 1,
                round_points=points,
                started_at=Now(),
                ends_at=Now() + timedelta(seconds=settings.ROUND_DURATION),
                answered_at=None,
                round_resolved=False,
                winner=None,
            )
        )
        if not updated:
            return False, 0, 0.0

        game = Game.objects.get(pk=1)
        game.attempted_teams.clear()
        delay = max(0.0, (game.ends_at - timezone.now()).total_seconds())
        return True, game.round_number, delay


def reset_round_db() -> None:
    with transaction.atomic():
        game = game_object()
        Game.objects.filter(pk=1).update(
            started_at=None,
            ends_at=None,
            answered_at=None,
            round_resolved=False,
            winner=None,
        )
        game.attempted_teams.clear()


def reset_game_db() -> None:
    with transaction.atomic():
        game = game_object()
        Game.objects.filter(pk=1).update(
            round_number=0,
            round_points=DEFAULT_ROUND_POINTS,
            started_at=None,
            ends_at=None,
            answered_at=None,
            round_resolved=False,
            winner=None,
        )
        game.attempted_teams.clear()
        Team.objects.all().delete()


def submit_answer_db(team_id: int, round_number: int) -> bool:
    with transaction.atomic():
        if not Team.objects.filter(pk=team_id).exists():
            return False

        if Game.objects.filter(pk=1, attempted_teams__id=team_id).exists():
            return False

        updated = Game.objects.filter(
            pk=1,
            round_number=round_number,
            started_at__isnull=False,
            ends_at__gt=Now(),
            winner__isnull=True,
            answered_at__isnull=True,
            round_resolved=False,
        ).update(
            winner_id=team_id,
            answered_at=Now(),
        )
        return bool(updated)


def judge_answer_db(is_correct: bool) -> tuple[bool, str, int, float]:
    with transaction.atomic():
        game_object()
        game = Game.objects.select_related("winner").get(pk=1)

        if (
            not game.winner_id
            or not game.answered_at
            or not game.ends_at
            or game.round_resolved
        ):
            return False, "", 0, 0.0

        winner_id = game.winner_id
        points = game.round_points

        if is_correct:
            Team.objects.filter(pk=winner_id).update(
                score=F("score") + points
            )
            Game.objects.filter(pk=1).update(round_resolved=True)
            return True, "correct", game.round_number, 0.0

        Team.objects.filter(pk=winner_id).update(score=F("score") - points)
        game.attempted_teams.add(winner_id)

        remaining = max(0.0, (game.ends_at - game.answered_at).total_seconds())
        attempted_ids = list(
            game.attempted_teams.values_list("id", flat=True)
        )
        has_other_teams = Team.objects.exclude(pk__in=attempted_ids).exists()
        now = timezone.now()

        if has_other_teams and remaining > 0.05:
            Game.objects.filter(pk=1).update(
                winner=None,
                answered_at=None,
                ends_at=now + timedelta(seconds=remaining),
            )
            return True, "running", game.round_number, remaining

        Game.objects.filter(pk=1).update(
            winner=None,
            answered_at=None,
            ends_at=now,
        )
        return True, "finished", game.round_number, 0.0


def _is_round_expired(round_number: int) -> bool:
    game = Game.objects.filter(pk=1).first()
    if not game or game.round_number != round_number:
        return False
    if (
        game.answered_at is not None
        or game.ends_at is None
        or game.round_resolved
    ):
        return False
    return game.ends_at <= timezone.now()


def cancel_round_timeout() -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = _round_timer_tasks.pop(loop, None)
    if task and not task.done():
        task.cancel()


def schedule_round_timeout(round_number: int, delay: float) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    cancel_round_timeout()

    async def _wait_and_finish() -> None:
        try:
            await asyncio.sleep(delay + 0.05)
            expired = await database_sync_to_async(_is_round_expired)(
                round_number
            )
            if expired:
                await broadcast_state()
        except asyncio.CancelledError:
            return

    _round_timer_tasks[loop] = loop.create_task(_wait_and_finish())


async def broadcast_state() -> None:
    channel_layer = get_channel_layer()
    if not channel_layer:
        return

    host_state = await database_sync_to_async(build_game_state)(
        include_teams=True
    )
    team_state = {k: v for k, v in host_state.items() if k != "teams"}

    await asyncio.gather(
        channel_layer.group_send(
            HOST_GROUP,
            {"type": "game.state", "data": host_state},
        ),
        channel_layer.group_send(
            TEAMS_GROUP,
            {"type": "game.state", "data": team_state},
        ),
    )


def broadcast_state_sync() -> None:
    channel_layer = get_channel_layer()
    if not channel_layer:
        return

    host_state = build_game_state(include_teams=True)
    team_state = {k: v for k, v in host_state.items() if k != "teams"}

    async_to_sync(channel_layer.group_send)(
        HOST_GROUP,
        {"type": "game.state", "data": host_state},
    )
    async_to_sync(channel_layer.group_send)(
        TEAMS_GROUP,
        {"type": "game.state", "data": team_state},
    )


def notify_team_updated_sync(team: Team) -> None:
    channel_layer = get_channel_layer()
    if not channel_layer:
        return

    async_to_sync(channel_layer.group_send)(
        team_group(team.pk),
        {
            "type": "team.updated",
            "team": {
                "id": team.pk,
                "name": team.name,
                "color": team.color,
            },
        },
    )


def notify_team_deleted_sync(team_id: int) -> None:
    channel_layer = get_channel_layer()
    if not channel_layer:
        return

    async_to_sync(channel_layer.group_send)(
        team_group(team_id),
        {"type": "team.deleted"},
    )

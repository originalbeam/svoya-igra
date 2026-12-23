from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.conf import settings

from .models import Team
from .services import (
    DEFAULT_ROUND_POINTS,
    HOST_GROUP,
    TEAMS_GROUP,
    broadcast_state,
    build_game_state,
    cancel_round_timeout,
    get_answer_lock,
    judge_answer_db,
    parse_round_points,
    reset_game_db,
    reset_round_db,
    schedule_round_timeout,
    start_round_db,
    submit_answer_db,
    team_group,
)


def _get_team(team_id):
    if not team_id:
        return None
    return Team.objects.filter(pk=team_id).first()


class GameConsumer(AsyncJsonWebsocketConsumer):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.is_host = False
        self.team_id = None
        self._groups_joined = []

    async def connect(self):
        user = self.scope.get("user")
        session = self.scope.get("session")

        self.is_host = bool(
            user
            and user.is_authenticated
            and user.is_staff
            and user.username == settings.HOST_USERNAME
        )

        if self.is_host:
            await self.channel_layer.group_add(HOST_GROUP, self.channel_name)
            self._groups_joined.append(HOST_GROUP)
            await self.accept()

            state = await database_sync_to_async(build_game_state)(
                include_teams=True
            )
            await self.send_json({"type": "state_update", "data": state})
            return

        team_id = session.get("team_id") if session else None
        team = await database_sync_to_async(_get_team)(team_id)
        if not team:
            await self.close(code=4003)
            return

        self.team_id = team.pk
        t_group = team_group(team.pk)
        await self.channel_layer.group_add(TEAMS_GROUP, self.channel_name)
        await self.channel_layer.group_add(t_group, self.channel_name)
        self._groups_joined.extend([TEAMS_GROUP, t_group])
        await self.accept()

        state = await database_sync_to_async(build_game_state)(
            include_teams=False
        )
        await self.send_json(
            {
                "type": "state_update",
                "data": state,
                "team": {
                    "id": team.pk,
                    "name": team.name,
                    "color": team.color,
                },
            }
        )

    async def disconnect(self, close_code):
        for group in self._groups_joined:
            await self.channel_layer.group_discard(group, self.channel_name)
        self._groups_joined.clear()

    async def receive_json(self, content, **kwargs):
        if not isinstance(content, dict):
            return

        msg_type = content.get("type")

        if msg_type == "answer" and self.team_id:
            try:
                round_number = int(content.get("round_number"))
            except (TypeError, ValueError):
                await self.send_json(
                    {"type": "error", "message": "Некорректный номер раунда."}
                )
                return

            async with get_answer_lock():
                success = await database_sync_to_async(submit_answer_db)(
                    self.team_id, round_number
                )

            await self.send_json({"type": "answer_result", "success": success})
            if success:
                cancel_round_timeout()
                await broadcast_state()
            return

        if msg_type == "start" and self.is_host:
            points = parse_round_points(
                content.get("points"), default=DEFAULT_ROUND_POINTS
            )
            if points is None:
                await self.send_json(
                    {
                        "type": "error",
                        "message": "Укажите корректное количество баллов (от 1 до 100000).",
                    }
                )
                return

            started, round_number, delay = await database_sync_to_async(
                start_round_db
            )(points)
            if not started:
                await self.send_json(
                    {
                        "type": "error",
                        "message": "Сначала завершите или оцените текущий раунд.",
                    }
                )
                return

            schedule_round_timeout(round_number, delay)
            await broadcast_state()
            return

        if msg_type == "judge" and self.is_host:
            correct = content.get("correct")
            if not isinstance(correct, bool):
                await self.send_json(
                    {"type": "error", "message": "Некорректный результат оценки."}
                )
                return

            async with get_answer_lock():
                ok, next_state, round_number, remaining = (
                    await database_sync_to_async(judge_answer_db)(correct)
                )

            if not ok:
                await self.send_json(
                    {"type": "error", "message": "Нет ответа для оценки."}
                )
                return

            if next_state == "running":
                schedule_round_timeout(round_number, remaining)
            else:
                cancel_round_timeout()

            await broadcast_state()
            return

        if msg_type == "reset" and self.is_host:
            await database_sync_to_async(reset_round_db)()
            cancel_round_timeout()
            await broadcast_state()
            return

        if msg_type == "reset_game" and self.is_host:
            async with get_answer_lock():
                await database_sync_to_async(reset_game_db)()
            cancel_round_timeout()
            await broadcast_state()

    async def game_state(self, event):
        await self.send_json({"type": "state_update", "data": event["data"]})

    async def team_updated(self, event):
        await self.send_json({"type": "team_updated", "team": event["team"]})

    async def team_deleted(self, event):
        await self.send_json({"type": "team_deleted"})
        await self.close(code=4003)

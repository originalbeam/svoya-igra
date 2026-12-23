import asyncio
from datetime import timedelta

from asgiref.sync import sync_to_async
from channels.testing import WebsocketCommunicator
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from config.asgi import application
from game.models import Game, Team
from game.services import build_game_state

User = get_user_model()


def _create_host():
    return User.objects.create_user(
        username=settings.HOST_USERNAME,
        password="host-secret-password",
        is_staff=True,
    )


def _session_cookie_header(client: Client) -> list[tuple[bytes, bytes]]:
    cookie_name = settings.SESSION_COOKIE_NAME
    session_key = client.cookies[cookie_name].value
    return [
        (b"cookie", f"{cookie_name}={session_key}".encode()),
        (b"origin", b"http://testserver"),
    ]


class TeamModerationTests(TestCase):
    def setUp(self):
        self.host = _create_host()
        self.team_a = Team.objects.create(
            name="Альфа",
            color="#3b82f6",
            members="Иван, Анна",
        )
        self.team_b = Team.objects.create(
            name="Бета",
            color="#ef4444",
            members="Пётр, Ольга",
        )

    def _host_client(self) -> Client:
        client = Client()
        client.force_login(self.host)
        return client

    def _team_client(self, team: Team) -> Client:
        client = Client()
        session = client.session
        session["team_id"] = team.pk
        session.save()
        return client

    def test_host_can_update_name_and_members_without_changing_color(self):
        client = self._host_client()
        response = client.post(
            reverse("update_team", args=[self.team_a.pk]),
            {
                "name": "Альфа-Модер",
                "members": "Иван, Мария, Сергей",
                "color": "#000000",  # should be ignored
                "score": "999",  # should be ignored
            },
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["success"])

        self.team_a.refresh_from_db()
        self.assertEqual(self.team_a.name, "Альфа-Модер")
        self.assertEqual(self.team_a.members, "Иван, Мария, Сергей")
        self.assertEqual(self.team_a.color, "#3b82f6")
        self.assertEqual(self.team_a.score, 0)

    def test_update_validates_duplicate_and_empty_fields(self):
        client = self._host_client()

        dup_resp = client.post(
            reverse("update_team", args=[self.team_a.pk]),
            {"name": "бета", "members": "Иван"},
        )
        self.assertEqual(dup_resp.status_code, 400)

        empty_resp = client.post(
            reverse("update_team", args=[self.team_a.pk]),
            {"name": "   ", "members": "Иван"},
        )
        self.assertEqual(empty_resp.status_code, 400)

        same_name_resp = client.post(
            reverse("update_team", args=[self.team_a.pk]),
            {"name": "Альфа", "members": "Новый состав"},
        )
        self.assertEqual(same_name_resp.status_code, 200)
        self.team_a.refresh_from_db()
        self.assertEqual(self.team_a.members, "Новый состав")

    def test_non_host_cannot_update_or_delete_team(self):
        team_client = self._team_client(self.team_a)

        resp_update = team_client.post(
            reverse("update_team", args=[self.team_b.pk]),
            {"name": "Хак", "members": "Кто-то"},
        )
        self.assertEqual(resp_update.status_code, 403)

        resp_delete = team_client.post(
            reverse("delete_team", args=[self.team_b.pk])
        )
        self.assertEqual(resp_delete.status_code, 403)
        self.assertTrue(Team.objects.filter(pk=self.team_b.pk).exists())

    def test_host_can_delete_team_completely_and_clears_winner(self):
        now = timezone.now()
        Game.objects.update_or_create(
            pk=1,
            defaults={
                "round_number": 3,
                "started_at": now - timedelta(seconds=2),
                "ends_at": now + timedelta(seconds=13),
                "answered_at": now,
                "winner": self.team_a,
            },
        )
        team_client = self._team_client(self.team_a)
        host_client = self._host_client()

        response = host_client.post(
            reverse("delete_team", args=[self.team_a.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Team.objects.filter(pk=self.team_a.pk).exists())

        state = build_game_state(include_teams=True)
        self.assertEqual(state["state"], "waiting")
        self.assertIsNone(state["winner"])
        self.assertEqual(len(state["teams"]), 1)

        # Deleted team page redirects to index and clears stale session
        page_resp = team_client.get(reverse("team"))
        self.assertRedirects(page_resp, reverse("index"))
        self.assertNotIn("team_id", team_client.session)

    def test_reset_game_endpoint_requires_host_and_clears_rounds_and_teams(self):
        team_client = self._team_client(self.team_a)
        forbidden = team_client.post(reverse("reset_game"))
        self.assertEqual(forbidden.status_code, 403)
        self.assertEqual(Team.objects.count(), 2)

        Game.objects.update_or_create(
            pk=1,
            defaults={"round_number": 5, "round_points": 400, "winner": self.team_a},
        )
        host_client = self._host_client()
        resp = host_client.post(reverse("reset_game"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Team.objects.count(), 0)

        state = build_game_state(include_teams=True)
        self.assertEqual(state["state"], "waiting")
        self.assertEqual(state["round_number"], 0)
        self.assertEqual(state["round_points"], 100)
        self.assertIsNone(state["winner"])
        self.assertEqual(state["teams"], [])
        self.assertEqual(state["leaderboard"], [])


class GameWebSocketTests(TransactionTestCase):
    async def _setup_host_and_teams(self):
        def _sync_setup():
            host = _create_host()
            team_a = Team.objects.create(
                name="Команда А", color="#22c55e", members="Алиса"
            )
            team_b = Team.objects.create(
                name="Команда Б", color="#f97316", members="Борис"
            )

            host_client = Client()
            host_client.force_login(host)

            client_a = Client()
            s_a = client_a.session
            s_a["team_id"] = team_a.pk
            s_a.save()
            client_a.cookies[settings.SESSION_COOKIE_NAME] = s_a.session_key

            client_b = Client()
            s_b = client_b.session
            s_b["team_id"] = team_b.pk
            s_b.save()
            client_b.cookies[settings.SESSION_COOKIE_NAME] = s_b.session_key

            return host_client, client_a, client_b, team_a, team_b

        return await sync_to_async(_sync_setup)()

    async def test_unauthenticated_websocket_rejected(self):
        comm = WebsocketCommunicator(
            application,
            "/ws/game/",
            headers=[(b"origin", b"http://testserver")],
        )
        connected, code = await comm.connect()
        self.assertFalse(connected)
        self.assertEqual(code, 4003)

    async def test_websocket_start_concurrent_answer_and_moderation(self):
        host_client, client_a, client_b, team_a, team_b = (
            await self._setup_host_and_teams()
        )

        host_ws = WebsocketCommunicator(
            application,
            "/ws/game/",
            headers=_session_cookie_header(host_client),
        )
        ws_a = WebsocketCommunicator(
            application,
            "/ws/game/",
            headers=_session_cookie_header(client_a),
        )
        ws_b = WebsocketCommunicator(
            application,
            "/ws/game/",
            headers=_session_cookie_header(client_b),
        )

        try:
            self.assertTrue((await host_ws.connect())[0])
            self.assertTrue((await ws_a.connect())[0])
            self.assertTrue((await ws_b.connect())[0])

            # Initial state pushed on connect
            host_init = await host_ws.receive_json_from()
            self.assertEqual(host_init["type"], "state_update")
            self.assertEqual(len(host_init["data"]["teams"]), 2)

            a_init = await ws_a.receive_json_from()
            self.assertEqual(a_init["type"], "state_update")
            self.assertNotIn("teams", a_init["data"])
            self.assertEqual(a_init["team"]["name"], "Команда А")

            b_init = await ws_b.receive_json_from()
            self.assertEqual(b_init["type"], "state_update")

            # Host starts round via WebSocket
            await host_ws.send_json_to({"type": "start"})
            host_started, a_started, b_started = await asyncio.gather(
                host_ws.receive_json_from(),
                ws_a.receive_json_from(),
                ws_b.receive_json_from(),
            )
            self.assertEqual(host_started["data"]["state"], "running")
            self.assertEqual(a_started["data"]["state"], "running")
            self.assertEqual(b_started["data"]["round_number"], 1)

            # Both teams press simultaneously
            await asyncio.gather(
                ws_a.send_json_to({"type": "answer", "round_number": 1}),
                ws_b.send_json_to({"type": "answer", "round_number": 1}),
            )

            async def _collect_answer_and_state(ws):
                msgs = [
                    await ws.receive_json_from(),
                    await ws.receive_json_from(),
                ]
                by_type = {m["type"]: m for m in msgs}
                return by_type["answer_result"], by_type["state_update"]

            (res_a, st_a), (res_b, st_b), host_ans = await asyncio.gather(
                _collect_answer_and_state(ws_a),
                _collect_answer_and_state(ws_b),
                host_ws.receive_json_from(),
            )

            # Exactly one team wins
            self.assertEqual(
                [res_a["success"], res_b["success"]].count(True), 1
            )
            winner_id = host_ans["data"]["winner"]["id"]
            self.assertEqual(host_ans["data"]["state"], "answered")
            self.assertEqual(st_a["data"]["winner"]["id"], winner_id)
            self.assertEqual(st_b["data"]["winner"]["id"], winner_id)

            # Host renames team A -> team A gets team_updated, host gets state_update
            resp = await sync_to_async(host_client.post)(
                reverse("update_team", args=[team_a.pk]),
                {"name": "Переименована", "members": "Алиса, Дима"},
            )
            self.assertEqual(resp.status_code, 200)

            a_events = [
                await ws_a.receive_json_from(),
                await ws_a.receive_json_from(),
            ]
            a_types = {m["type"]: m for m in a_events}
            self.assertIn("team_updated", a_types)
            self.assertEqual(a_types["team_updated"]["team"]["name"], "Переименована")

            host_upd = await host_ws.receive_json_from()
            names = [t["name"] for t in host_upd["data"]["teams"]]
            self.assertIn("Переименована", names)

            # Drain state_update on ws_b from team A save
            await ws_b.receive_json_from()

            # Host deletes team B -> team B gets team_deleted & closes 4003
            del_resp = await sync_to_async(host_client.post)(
                reverse("delete_team", args=[team_b.pk])
            )
            self.assertEqual(del_resp.status_code, 200)

            b_deleted = await ws_b.receive_json_from()
            self.assertEqual(b_deleted["type"], "team_deleted")
            close_msg = await ws_b.receive_output()
            self.assertEqual(close_msg["type"], "websocket.close")
            self.assertEqual(close_msg["code"], 4003)

            host_after_del = await host_ws.receive_json_from()
            self.assertEqual(len(host_after_del["data"]["teams"]), 1)
        finally:
            await host_ws.disconnect()
            await ws_a.disconnect()
            await ws_b.disconnect()

    @override_settings(ROUND_DURATION=1)
    async def test_round_auto_finishes_via_websocket_without_polling(self):
        host_client, _, _, _, _ = await self._setup_host_and_teams()
        host_ws = WebsocketCommunicator(
            application,
            "/ws/game/",
            headers=_session_cookie_header(host_client),
        )
        try:
            self.assertTrue((await host_ws.connect())[0])
            await host_ws.receive_json_from()  # initial state

            await host_ws.send_json_to({"type": "start"})
            running_msg = await host_ws.receive_json_from()
            self.assertEqual(running_msg["data"]["state"], "running")

            # Server automatically pushes "finished" after ROUND_DURATION
            finished_msg = await host_ws.receive_json_from(timeout=3)
            self.assertEqual(finished_msg["data"]["state"], "finished")
            self.assertEqual(finished_msg["data"]["remaining"], 0)
        finally:
            await host_ws.disconnect()

    async def test_scoring_rebound_negative_score_and_leaderboard(self):
        host_client, client_a, client_b, team_a, team_b = (
            await self._setup_host_and_teams()
        )

        host_ws = WebsocketCommunicator(
            application,
            "/ws/game/",
            headers=_session_cookie_header(host_client),
        )
        ws_a = WebsocketCommunicator(
            application,
            "/ws/game/",
            headers=_session_cookie_header(client_a),
        )
        ws_b = WebsocketCommunicator(
            application,
            "/ws/game/",
            headers=_session_cookie_header(client_b),
        )

        try:
            self.assertTrue((await host_ws.connect())[0])
            self.assertTrue((await ws_a.connect())[0])
            self.assertTrue((await ws_b.connect())[0])

            await asyncio.gather(
                host_ws.receive_json_from(),
                ws_a.receive_json_from(),
                ws_b.receive_json_from(),
            )

            # Invalid points rejected
            await host_ws.send_json_to({"type": "start", "points": 0})
            err_points = await host_ws.receive_json_from()
            self.assertEqual(err_points["type"], "error")

            # Start round 1 for 300 points
            await host_ws.send_json_to({"type": "start", "points": 300})
            h_s, a_s, b_s = await asyncio.gather(
                host_ws.receive_json_from(),
                ws_a.receive_json_from(),
                ws_b.receive_json_from(),
            )
            self.assertEqual(h_s["data"]["round_points"], 300)
            self.assertEqual(a_s["data"]["round_points"], 300)
            self.assertEqual(b_s["data"]["state"], "running")

            # Team A buzzes first
            await ws_a.send_json_to({"type": "answer", "round_number": 1})
            res_a = await ws_a.receive_json_from()
            self.assertEqual(res_a, {"type": "answer_result", "success": True})
            await asyncio.gather(
                host_ws.receive_json_from(),
                ws_a.receive_json_from(),
                ws_b.receive_json_from(),
            )

            # Host cannot start next round before judging
            await host_ws.send_json_to({"type": "start", "points": 200})
            err_locked = await host_ws.receive_json_from()
            self.assertEqual(err_locked["type"], "error")

            # Host judges Team A wrong -> -300 and round resumes for Team B
            await host_ws.send_json_to({"type": "judge", "correct": False})
            h_w, a_w, b_w = await asyncio.gather(
                host_ws.receive_json_from(),
                ws_a.receive_json_from(),
                ws_b.receive_json_from(),
            )
            self.assertEqual(h_w["data"]["state"], "running")
            self.assertIsNone(h_w["data"]["winner"])
            self.assertEqual(h_w["data"]["attempted_team_ids"], [team_a.pk])
            self.assertEqual(a_w["data"]["attempted_team_ids"], [team_a.pk])
            self.assertGreater(b_w["data"]["remaining"], 0)

            # Team A cannot buzz again in round 1
            await ws_a.send_json_to({"type": "answer", "round_number": 1})
            retry_a = await ws_a.receive_json_from()
            self.assertEqual(
                retry_a, {"type": "answer_result", "success": False}
            )

            # Team B buzzes on rebound and wins floor
            await ws_b.send_json_to({"type": "answer", "round_number": 1})
            res_b = await ws_b.receive_json_from()
            self.assertEqual(res_b, {"type": "answer_result", "success": True})
            h_b, _, _ = await asyncio.gather(
                host_ws.receive_json_from(),
                ws_a.receive_json_from(),
                ws_b.receive_json_from(),
            )
            self.assertEqual(h_b["data"]["winner"]["id"], team_b.pk)

            # Host judges Team B correct -> +300, state="correct", leaderboard updated
            await host_ws.send_json_to({"type": "judge", "correct": True})
            h_c, a_c, b_c = await asyncio.gather(
                host_ws.receive_json_from(),
                ws_a.receive_json_from(),
                ws_b.receive_json_from(),
            )
            self.assertEqual(h_c["data"]["state"], "correct")
            self.assertEqual(a_c["data"]["state"], "correct")
            self.assertEqual(b_c["data"]["state"], "correct")

            expected_lb = [
                {
                    "id": team_b.pk,
                    "name": "Команда Б",
                    "color": "#f97316",
                    "score": 300,
                },
                {
                    "id": team_a.pk,
                    "name": "Команда А",
                    "color": "#22c55e",
                    "score": -300,
                },
            ]
            self.assertEqual(a_c["data"]["leaderboard"], expected_lb)
            self.assertEqual(b_c["data"]["leaderboard"], expected_lb)

            # Duplicate judge is rejected and does not double points
            await host_ws.send_json_to({"type": "judge", "correct": True})
            dup_judge = await host_ws.receive_json_from()
            self.assertEqual(dup_judge["type"], "error")
            await sync_to_async(team_b.refresh_from_db)()
            self.assertEqual(team_b.score, 300)

            # Host can start round 2 with new points; attempted_team_ids clears
            await host_ws.send_json_to({"type": "start", "points": 200})
            h_r2, _, _ = await asyncio.gather(
                host_ws.receive_json_from(),
                ws_a.receive_json_from(),
                ws_b.receive_json_from(),
            )
            self.assertEqual(h_r2["data"]["round_number"], 2)
            self.assertEqual(h_r2["data"]["round_points"], 200)
            self.assertEqual(h_r2["data"]["attempted_team_ids"], [])
        finally:
            await host_ws.disconnect()
            await ws_a.disconnect()
            await ws_b.disconnect()

    async def test_all_teams_wrong_finishes_round_immediately(self):
        host_client, client_a, client_b, _, _ = (
            await self._setup_host_and_teams()
        )
        host_ws = WebsocketCommunicator(
            application,
            "/ws/game/",
            headers=_session_cookie_header(host_client),
        )
        ws_a = WebsocketCommunicator(
            application,
            "/ws/game/",
            headers=_session_cookie_header(client_a),
        )
        ws_b = WebsocketCommunicator(
            application,
            "/ws/game/",
            headers=_session_cookie_header(client_b),
        )
        try:
            self.assertTrue((await host_ws.connect())[0])
            self.assertTrue((await ws_a.connect())[0])
            self.assertTrue((await ws_b.connect())[0])
            await asyncio.gather(
                host_ws.receive_json_from(),
                ws_a.receive_json_from(),
                ws_b.receive_json_from(),
            )

            await host_ws.send_json_to({"type": "start", "points": 150})
            await asyncio.gather(
                host_ws.receive_json_from(),
                ws_a.receive_json_from(),
                ws_b.receive_json_from(),
            )

            # Team A answers wrong
            await ws_a.send_json_to({"type": "answer", "round_number": 1})
            await ws_a.receive_json_from()
            await asyncio.gather(
                host_ws.receive_json_from(),
                ws_a.receive_json_from(),
                ws_b.receive_json_from(),
            )
            await host_ws.send_json_to({"type": "judge", "correct": False})
            await asyncio.gather(
                host_ws.receive_json_from(),
                ws_a.receive_json_from(),
                ws_b.receive_json_from(),
            )

            # Team B answers wrong -> all teams attempted -> finished immediately
            await ws_b.send_json_to({"type": "answer", "round_number": 1})
            await ws_b.receive_json_from()
            await asyncio.gather(
                host_ws.receive_json_from(),
                ws_a.receive_json_from(),
                ws_b.receive_json_from(),
            )
            await host_ws.send_json_to({"type": "judge", "correct": False})
            h_fin, a_fin, b_fin = await asyncio.gather(
                host_ws.receive_json_from(),
                ws_a.receive_json_from(),
                ws_b.receive_json_from(),
            )
            self.assertEqual(h_fin["data"]["state"], "finished")
            self.assertTrue(h_fin["data"]["all_attempted"])
            self.assertEqual(a_fin["data"]["state"], "finished")
            self.assertEqual(b_fin["data"]["leaderboard"][0]["score"], -150)
            self.assertEqual(b_fin["data"]["leaderboard"][1]["score"], -150)
        finally:
            await host_ws.disconnect()
            await ws_a.disconnect()
            await ws_b.disconnect()

    async def test_websocket_reset_game_clears_rounds_and_disconnects_all_teams(self):
        host_client, client_a, client_b, _, _ = (
            await self._setup_host_and_teams()
        )
        host_ws = WebsocketCommunicator(
            application,
            "/ws/game/",
            headers=_session_cookie_header(host_client),
        )
        ws_a = WebsocketCommunicator(
            application,
            "/ws/game/",
            headers=_session_cookie_header(client_a),
        )
        ws_b = WebsocketCommunicator(
            application,
            "/ws/game/",
            headers=_session_cookie_header(client_b),
        )
        try:
            self.assertTrue((await host_ws.connect())[0])
            self.assertTrue((await ws_a.connect())[0])
            self.assertTrue((await ws_b.connect())[0])
            await asyncio.gather(
                host_ws.receive_json_from(),
                ws_a.receive_json_from(),
                ws_b.receive_json_from(),
            )

            # Start round 1
            await host_ws.send_json_to({"type": "start", "points": 300})
            await asyncio.gather(
                host_ws.receive_json_from(),
                ws_a.receive_json_from(),
                ws_b.receive_json_from(),
            )

            # Full game reset by host
            await host_ws.send_json_to({"type": "reset_game"})

            async def _expect_kicked(ws):
                while True:
                    msg = await ws.receive_json_from()
                    if msg["type"] == "team_deleted":
                        close_msg = await ws.receive_output()
                        return close_msg

            close_a, close_b = await asyncio.gather(
                _expect_kicked(ws_a),
                _expect_kicked(ws_b),
            )
            self.assertEqual(close_a["type"], "websocket.close")
            self.assertEqual(close_a["code"], 4003)
            self.assertEqual(close_b["type"], "websocket.close")
            self.assertEqual(close_b["code"], 4003)

            host_reset = await host_ws.receive_json_from()
            self.assertEqual(host_reset["data"]["state"], "waiting")
            self.assertEqual(host_reset["data"]["round_number"], 0)
            self.assertEqual(host_reset["data"]["round_points"], 100)
            self.assertEqual(host_reset["data"]["teams"], [])
            self.assertEqual(host_reset["data"]["leaderboard"], [])

            team_count = await sync_to_async(Team.objects.count)()
            self.assertEqual(team_count, 0)
        finally:
            await host_ws.disconnect()
            await ws_a.disconnect()
            await ws_b.disconnect()

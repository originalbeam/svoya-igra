from django.urls import path
from . import views

urlpatterns = [
    path("", views.index, name="index"),
    path("register/", views.register, name="register"),
    path("host-login/", views.host_login, name="host_login"),
    path("team/", views.team_page, name="team"),
    path("dashboard/", views.dashboard, name="dashboard"),
    path("logout/", views.logout_view, name="logout"),
    path("api/status/", views.status, name="status"),
    path("api/start/", views.start, name="start"),
    path("api/judge/", views.judge, name="judge"),
    path("api/answer/", views.answer, name="answer"),
    path("api/reset/", views.reset, name="reset"),
    path("api/reset-game/", views.reset_game, name="reset_game"),
    path(
        "api/teams/<int:team_id>/update/",
        views.update_team,
        name="update_team",
    ),
    path(
        "api/teams/<int:team_id>/delete/",
        views.delete_team,
        name="delete_team",
    ),
]

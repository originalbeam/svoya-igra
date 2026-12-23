from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from .models import Team
from .services import (
    DEFAULT_ROUND_POINTS,
    broadcast_state_sync,
    build_game_state,
    game_object,
    judge_answer_db,
    parse_round_points,
    reset_game_db,
    reset_round_db,
    start_round_db,
    submit_answer_db,
)


def _team_name_exists(name: str, *, exclude_pk=None) -> bool:
    folded = name.casefold()
    qs = Team.objects.all()
    if exclude_pk is not None:
        qs = qs.exclude(pk=exclude_pk)
    return any(
        existing.casefold() == folded
        for existing in qs.values_list("name", flat=True)
    )


def current_team(request):
    team_id = request.session.get("team_id")
    if not team_id:
        return None
    team = Team.objects.filter(pk=team_id).first()
    if not team:
        request.session.pop("team_id", None)
    return team


def is_host(request):
    return (
        request.user.is_authenticated
        and request.user.is_staff
        and request.user.username == settings.HOST_USERNAME
    )


def host_required(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not is_host(request):
            if request.path.startswith("/api/"):
                return JsonResponse(
                    {"error": "Нет доступа."},
                    status=403,
                )
            return redirect("index")
        return view(request, *args, **kwargs)
    return wrapped


@never_cache
def index(request):
    if is_host(request):
        return redirect("dashboard")
    if current_team(request):
        return redirect("team")
    return render(request, "game/index.html")


@require_POST
def register(request):
    if current_team(request):
        return redirect("team")

    name = request.POST.get("name", "").strip()
    color = request.POST.get("color", "").strip()
    members = request.POST.get("members", "").strip()

    if not name or not color or not members:
        messages.error(request, "Заполните все поля.")
        return redirect("index")

    if _team_name_exists(name):
        messages.error(request, "Команда с таким названием уже существует.")
        return redirect("index")

    team = Team(name=name, color=color, members=members)

    try:
        team.full_clean()
        team.save()
    except (ValidationError, IntegrityError):
        messages.error(
            request,
            "Не удалось зарегистрировать команду. Проверьте данные.",
        )
        return redirect("index")

    request.session.cycle_key()
    request.session["team_id"] = team.pk
    return redirect("team")


@require_POST
def host_login(request):
    user = authenticate(
        request,
        username=settings.HOST_USERNAME,
        password=request.POST.get("password", ""),
    )

    if user and user.is_staff:
        login(request, user)
        return redirect("dashboard")

    messages.error(request, "Неверный пароль ведущего.")
    return redirect("index")


@never_cache
def team_page(request):
    team = current_team(request)
    if not team:
        return redirect("index")

    game_object()
    return render(request, "game/team.html", {"team": team})


@host_required
@never_cache
def dashboard(request):
    game_object()
    return render(request, "game/dashboard.html")


@require_POST
def logout_view(request):
    logout(request)
    return redirect("index")


@never_cache
def status(request):
    host = is_host(request)

    if not host and not current_team(request):
        return JsonResponse({"error": "Нет доступа."}, status=403)

    return JsonResponse(build_game_state(include_teams=host))


@host_required
@require_POST
def start(request):
    points = parse_round_points(
        request.POST.get("points"), default=DEFAULT_ROUND_POINTS
    )
    if points is None:
        return JsonResponse(
            {"error": "Укажите корректное количество баллов (от 1 до 100000)."},
            status=400,
        )

    started, _, _ = start_round_db(points)
    if not started:
        return JsonResponse(
            {"error": "Сначала завершите или оцените текущий раунд."},
            status=409,
        )

    broadcast_state_sync()
    return JsonResponse({"success": True})


@host_required
@require_POST
def judge(request):
    raw = request.POST.get("correct", "").strip().lower()
    if raw in ("true", "1", "yes"):
        is_correct = True
    elif raw in ("false", "0", "no"):
        is_correct = False
    else:
        return JsonResponse(
            {"error": "Некорректный результат оценки."},
            status=400,
        )

    ok, next_state, _, _ = judge_answer_db(is_correct)
    if not ok:
        return JsonResponse(
            {"error": "Нет ответа для оценки."},
            status=409,
        )

    broadcast_state_sync()
    return JsonResponse({"success": True, "state": next_state})


@require_POST
def answer(request):
    team = current_team(request)

    if not team:
        return JsonResponse(
            {"error": "Команда не зарегистрирована."},
            status=403,
        )

    try:
        round_number = int(request.POST.get("round_number", ""))
    except (ValueError, TypeError):
        return JsonResponse(
            {"error": "Некорректный номер раунда."},
            status=400,
        )

    success = submit_answer_db(team.pk, round_number)
    if success:
        broadcast_state_sync()

    return JsonResponse({"success": success})


@host_required
@require_POST
def reset(request):
    reset_round_db()
    broadcast_state_sync()
    return JsonResponse({"success": True})


@host_required
@require_POST
def reset_game(request):
    reset_game_db()
    broadcast_state_sync()
    return JsonResponse({"success": True})


@host_required
@require_POST
def update_team(request, team_id):
    team = Team.objects.filter(pk=team_id).first()
    if not team:
        return JsonResponse({"error": "Команда не найдена."}, status=404)

    name = request.POST.get("name", "").strip()
    members = request.POST.get("members", "").strip()

    if not name or not members:
        return JsonResponse(
            {"error": "Заполните название и состав команды."},
            status=400,
        )

    if _team_name_exists(name, exclude_pk=team.pk):
        return JsonResponse(
            {"error": "Команда с таким названием уже существует."},
            status=400,
        )

    team.name = name
    team.members = members

    try:
        team.full_clean()
        team.save(update_fields=["name", "members"])
    except (ValidationError, IntegrityError):
        return JsonResponse(
            {"error": "Не удалось сохранить изменения. Проверьте данные."},
            status=400,
        )

    return JsonResponse(
        {
            "success": True,
            "team": {
                "id": team.pk,
                "name": team.name,
                "color": team.color,
                "members": team.members,
            },
        }
    )


@host_required
@require_POST
def delete_team(request, team_id):
    team = Team.objects.filter(pk=team_id).first()
    if not team:
        return JsonResponse({"error": "Команда не найдена."}, status=404)

    team.delete()
    return JsonResponse({"success": True})

from django.contrib import admin
from .models import Game, Team


@admin.register(Team)
class TeamAdmin(admin.ModelAdmin):
    list_display = ("name", "score", "color", "members", "created_at")
    search_fields = ("name", "members")


@admin.register(Game)
class GameAdmin(admin.ModelAdmin):
    list_display = (
        "round_number",
        "round_points",
        "started_at",
        "ends_at",
        "winner",
        "round_resolved",
    )
    readonly_fields = (
        "round_number",
        "round_points",
        "started_at",
        "ends_at",
        "answered_at",
        "round_resolved",
        "winner",
        "attempted_teams",
    )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

from django.db.models.signals import post_delete, post_save, pre_delete
from django.dispatch import receiver

from .models import Game, Team
from .services import (
    broadcast_state_sync,
    notify_team_deleted_sync,
    notify_team_updated_sync,
)


@receiver(pre_delete, sender=Team)
def clear_deleted_winner(sender, instance, **kwargs):
    game = Game.objects.filter(pk=1, winner=instance).first()
    if game:
        Game.objects.filter(pk=1).update(
            started_at=None,
            ends_at=None,
            answered_at=None,
            round_resolved=False,
            winner=None,
        )
        game.attempted_teams.clear()


@receiver(post_save, sender=Team)
def on_team_saved(sender, instance, created, **kwargs):
    if kwargs.get("raw"):
        return
    if not created:
        notify_team_updated_sync(instance)
    broadcast_state_sync()


@receiver(post_delete, sender=Team)
def on_team_deleted(sender, instance, **kwargs):
    notify_team_deleted_sync(instance.pk)
    broadcast_state_sync()

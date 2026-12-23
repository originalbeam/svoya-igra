from django.core.validators import RegexValidator
from django.db import models


class Team(models.Model):
    name = models.CharField(
        max_length=50,
        unique=True,
        verbose_name="Название",
    )
    color = models.CharField(
        max_length=7,
        validators=[
            RegexValidator(
                regex=r"^#[0-9a-fA-F]{6}$",
                message="Некорректный цвет.",
            )
        ],
        verbose_name="Цвет",
    )
    members = models.TextField(
        max_length=1000,
        verbose_name="Участники",
    )
    score = models.IntegerField(
        default=0,
        verbose_name="Баллы",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]
        verbose_name = "Команда"
        verbose_name_plural = "Команды"

    def __str__(self):
        return self.name


class Game(models.Model):
    round_number = models.PositiveIntegerField(default=0)
    round_points = models.PositiveIntegerField(
        default=100,
        verbose_name="Баллы за раунд",
    )
    started_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)
    answered_at = models.DateTimeField(null=True, blank=True)
    round_resolved = models.BooleanField(
        default=False,
        verbose_name="Раунд завершён ответом",
    )
    winner = models.ForeignKey(
        Team,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    attempted_teams = models.ManyToManyField(
        Team,
        blank=True,
        related_name="attempted_games",
        verbose_name="Уже отвечавшие команды",
    )

    class Meta:
        verbose_name = "Игра"
        verbose_name_plural = "Игры"

    def __str__(self):
        return f"Раунд №{self.round_number}"

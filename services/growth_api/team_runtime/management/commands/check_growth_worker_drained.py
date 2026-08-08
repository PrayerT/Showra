from django.core.management.base import BaseCommand, CommandError

from team_runtime.models import TeamRun, TeamRunStatus


class Command(BaseCommand):
    help = "Refuse a normal Worker shutdown while a PINNED TeamRun is open."

    def add_arguments(self, parser):
        parser.add_argument(
            "--task-queue",
            help="Limit the drainage check to RuntimeBindings owned by one Worker queue.",
        )

    def handle(self, *args, **options):
        filters = {"status__in": [TeamRunStatus.QUEUED, TeamRunStatus.RUNNING]}
        task_queue = options.get("task_queue")
        if task_queue:
            filters["runtime_binding__task_queue"] = task_queue
        active_ids = list(
            TeamRun.objects.filter(**filters)
            .order_by("created_at")
            .values_list("id", flat=True)[:10]
        )
        if active_ids:
            raise CommandError(
                "PINNED TeamRun 仍在排队或执行，拒绝停止旧 Worker: "
                + ", ".join(str(value) for value in active_ids)
            )
        self.stdout.write(self.style.SUCCESS("Growth Worker drainage check passed."))

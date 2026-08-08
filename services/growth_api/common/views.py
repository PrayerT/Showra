from django.db import connection
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView


class LivenessView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        return Response(
            {
                "status": "ok",
                "service": "showra-growth-api",
                "phase": "slice-2",
            }
        )


class ReadinessView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        with connection.cursor() as cursor:
            for table in (
                "django_migrations",
                "organizations_organization",
                "teams_companygrowthteam",
                "teams_growthmandate",
                "team_runtime_teamruntimebinding",
                "team_runtime_teamrun",
                "team_runtime_runtimeoutboxmessage",
                "portfolio_portfolioreadmodel",
                "portfolio_portfoliosnapshot",
                "portfolio_productpromotionassessment",
                "portfolio_productmarkethypothesis",
                "portfolio_opportunitybacklogitem",
            ):
                cursor.execute(f"SELECT 1 FROM {connection.ops.quote_name(table)} LIMIT 0")
        return Response(
            {
                "status": "ready",
                "service": "showra-growth-api",
                "dependencies": {"database": "ok"},
            }
        )

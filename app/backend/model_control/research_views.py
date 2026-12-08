# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Deep research API (engine in ``research.py``).

- ``GET  /models-api/research/status/?deploy_id=``: whether research can run now, and why not.
- ``POST /models-api/research/`` ``{question, depth, deploy_id}``: start a job.
- ``GET  /models-api/research/<id>/``: the job, its plan, progress, sources and report.
- ``POST /models-api/research/<id>/stop/``; ``DELETE /models-api/research/<id>/`` (409 while running).
"""

from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from shared_config.logger_config import get_logger

from . import research

logger = get_logger(__name__)


def _error(e: research.ResearchError) -> Response:
    return Response({"error": str(e)}, status=e.status)


class ResearchStatusView(APIView):
    def get(self, request, *args, **kwargs):
        return Response(research.check(request.query_params.get("deploy_id")))


class ResearchJobsView(APIView):
    def post(self, request, *args, **kwargs):
        research.resume_interrupted()
        data = request.data if isinstance(request.data, dict) else {}
        try:
            job = research.start(
                data.get("question"),
                data.get("depth", "standard"),
                data.get("deploy_id"),
            )
        except research.ResearchError as e:
            return _error(e)
        return Response({"job": job}, status=status.HTTP_201_CREATED)


class ResearchJobView(APIView):
    def get(self, request, job_id, *args, **kwargs):
        research.resume_interrupted()
        try:
            return Response(research.detail(job_id))
        except research.ResearchError as e:
            return _error(e)

    def delete(self, request, job_id, *args, **kwargs):
        try:
            research.delete(job_id)
        except research.ResearchError as e:
            return _error(e)
        return Response({"deleted": True})


class ResearchStopView(APIView):
    def post(self, request, job_id, *args, **kwargs):
        try:
            job = research.stop(job_id)
        except research.ResearchError as e:
            return _error(e)
        return Response({"job": job})

# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Deep research API (engine in ``research.py``).

- ``GET  /models-api/research/status/?deploy_id=``: whether research can run now, and why not.
- ``POST /models-api/research/`` ``{question, depth, deploy_id}``: start a job (429 when 3 are active).
- ``GET  /models-api/research/<id>/``: the job, its plan, progress, sources and report.
- ``POST /models-api/research/<id>/stop/``; ``DELETE /models-api/research/<id>/`` (409 while running).

These are async views that run their work with ``asyncio.to_thread``: under
uvicorn every sync view shares one thread, and the readiness check reads the
deploy cache, which may probe containers and Docker.
"""

import asyncio
import json

from django.http import JsonResponse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from . import research


def _error(e: research.ResearchError) -> JsonResponse:
    return JsonResponse({"error": str(e)}, status=e.status)


def _json_body(request):
    """The request's JSON object, or None when it isn't one."""
    if request.content_type != "application/json":
        return None
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


@method_decorator(csrf_exempt, name="dispatch")
class ResearchStatusView(View):
    async def get(self, request, *args, **kwargs):
        status = await asyncio.to_thread(research.check, request.GET.get("deploy_id"))
        return JsonResponse(status)


@method_decorator(csrf_exempt, name="dispatch")
class ResearchJobsView(View):
    async def post(self, request, *args, **kwargs):
        data = _json_body(request)
        if data is None:
            return JsonResponse(
                {"error": "Send a JSON object (Content-Type: application/json)."},
                status=415,
            )
        await asyncio.to_thread(research.resume_interrupted)
        try:
            job = await asyncio.to_thread(
                research.start,
                data.get("question"),
                data.get("depth", "standard"),
                data.get("deploy_id"),
            )
        except research.ResearchError as e:
            return _error(e)
        return JsonResponse({"job": job}, status=201)


@method_decorator(csrf_exempt, name="dispatch")
class ResearchJobView(View):
    async def get(self, request, job_id, *args, **kwargs):
        await asyncio.to_thread(research.resume_interrupted)
        try:
            return JsonResponse(await asyncio.to_thread(research.detail, job_id))
        except research.ResearchError as e:
            return _error(e)

    async def delete(self, request, job_id, *args, **kwargs):
        try:
            return JsonResponse(await asyncio.to_thread(research.delete, job_id))
        except research.ResearchError as e:
            return _error(e)


@method_decorator(csrf_exempt, name="dispatch")
class ResearchStopView(View):
    async def post(self, request, job_id, *args, **kwargs):
        try:
            job = await asyncio.to_thread(research.stop, job_id)
        except research.ResearchError as e:
            return _error(e)
        return JsonResponse({"job": job})

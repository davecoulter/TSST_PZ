"""The two endpoints calculation workers call (#95). Not part of the public API: they're outside the
/api/ router, and they take only a DRF token for a user with the work_calculations permission (the
"Calculation Workers" group; the inference container's service user, inference-worker). See #17's
comment of 2026-12-16 for how this fits the site-wide move to tokens.

POST /worker/claim/
    {"calculations": ["seldon"], "limit": 1, "worker": {"version": {...}, "host": "..."}}
    -> 200 [{"run_id", "calculation", "lease_token", "lease_until", "input": {...}}], [] when there's no work
POST /worker/runs/<run_id>/result/
    {"lease_token": "...", "status": "SUCCESSFUL"|"FAILED", "result": {...}, "message": "", "manifest": {...}}
    -> 200 {"run_id", "status"}; 404 unknown run; 409 the poster no longer holds the run's lease
"""
from rest_framework import status as http
from rest_framework.authentication import TokenAuthentication
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from YSE_App.data import CalculationService
from YSE_App.models import CalculationRun

MAX_CLAIM = 500


class CanWorkCalculations(BasePermission):
    message = 'Only calculation workers may do this.'

    def has_permission(self, request, view):
        return request.user.has_perm('YSE_App.work_calculations')


class WorkerView(APIView):
    authentication_classes = [TokenAuthentication]
    permission_classes = [IsAuthenticated, CanWorkCalculations]


def _bad(message):
    return Response({'detail': message}, status=http.HTTP_400_BAD_REQUEST)


class ClaimView(WorkerView):

    def post(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        calculations = data.get('calculations')
        known = set(CalculationRun.Calculation.values)
        if (not isinstance(calculations, list) or not calculations
                or not all(isinstance(c, str) and c in known for c in calculations)):
            return _bad('calculations must be a non-empty list of: %s' % ', '.join(sorted(known)))
        limit = data.get('limit', 1)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_CLAIM:
            return _bad('limit must be a whole number from 1 to %d' % MAX_CLAIM)
        worker = data.get('worker', {})
        if not isinstance(worker, dict) or not isinstance(worker.get('version', {}), dict):
            return _bad('worker must be {"version": {...}, "host": "..."}')

        handed = CalculationService.claim(request.user, calculations, limit, worker)
        return Response([{
            'run_id': str(run.run_id),
            'calculation': run.calculation,
            'lease_token': str(run.lease_token),
            'lease_until': run.lease_until.isoformat(),
            'input': document,
        } for run, document in handed])


class ResultView(WorkerView):

    def post(self, request, run_id):
        data = request.data if isinstance(request.data, dict) else {}
        status = data.get('status')
        if status not in (CalculationRun.Status.SUCCESSFUL, CalculationRun.Status.FAILED):
            return _bad('status must be SUCCESSFUL or FAILED')
        result, message, extra = data.get('result'), data.get('message', ''), data.get('manifest') or {}
        if result is not None and not isinstance(result, dict):
            return _bad('result must be an object or null')
        if not isinstance(message, str) or not isinstance(extra, dict):
            return _bad('message must be text and manifest an object')
        try:
            run = CalculationService.finish(request.user, run_id, data.get('lease_token'), status, result,
                                            message, extra)
        except CalculationService.RunNotFound:
            return Response({'detail': 'No such run.'}, status=http.HTTP_404_NOT_FOUND)
        except CalculationService.LeaseLost:
            return Response({'detail': 'This worker no longer holds the run (finished, expired or claimed '
                                       'again); the result was not recorded.'}, status=http.HTTP_409_CONFLICT)
        return Response({'run_id': str(run.run_id), 'status': run.status})

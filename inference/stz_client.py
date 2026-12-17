"""The worker's side of STZ's two worker endpoints (#95; YSE_App/worker_api.py).

The worker authenticates with a DRF token for STZ's service user (inference-worker) and never touches
STZ's database: it gets each run's input document with the claim and posts the result back.
"""
import logging
import time

import requests

log = logging.getLogger(__name__)


class StzUnavailable(Exception):
    """STZ didn't answer, or answered with a server error: try again later."""


class StzClient:

    def __init__(self, base_url, token, timeout=30, session=None):
        self.base_url = base_url.rstrip('/')
        self.timeout = timeout
        self.session = session or requests.Session()
        self.session.headers['Authorization'] = 'Token ' + token

    def _post(self, path, body):
        try:
            response = self.session.post(self.base_url + path, json=body, timeout=self.timeout)
        except requests.RequestException as e:
            raise StzUnavailable(str(e)) from e
        if response.status_code >= 500:
            raise StzUnavailable('%s answered %d' % (path, response.status_code))
        return response

    def claim(self, calculations, limit, worker):
        """Up to `limit` runs: [{'run_id', 'calculation', 'lease_token', 'lease_until', 'input'}]."""
        response = self._post('/worker/claim/', {'calculations': calculations, 'limit': limit, 'worker': worker})
        response.raise_for_status()  # 4xx here is a bug or a bad token: let it stop the worker
        return response.json()

    def post_result(self, run_id, lease_token, outcome, retries=5, wait=5.0, sleep=time.sleep):
        """Post one run's outcome. Returns True if STZ recorded it, False if STZ refused it because this
        worker no longer holds the run (409) or the run is gone (404). Retries while STZ is unavailable:
        the lease keeps the run ours meanwhile."""
        body = {'lease_token': lease_token, 'status': outcome.status, 'result': outcome.result,
                'message': outcome.message, 'manifest': outcome.extra}
        for attempt in range(retries + 1):
            try:
                response = self._post('/worker/runs/%s/result/' % run_id, body)
            except StzUnavailable:
                if attempt == retries:
                    raise
                sleep(wait * (attempt + 1))
                continue
            if response.status_code in (404, 409):
                log.warning('STZ refused the result for run %s: %s', run_id, response.text[:200])
                return False
            response.raise_for_status()
            return True

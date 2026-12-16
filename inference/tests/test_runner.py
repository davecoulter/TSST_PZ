"""The runner and STZ client against a fake STZ (no network, no SELDON). Run inside the image:
    docker run --rm stz_inference:dev python -m pytest -q tests
"""
import types

import pytest
import requests

from plugins.base import FAILED, SUCCESSFUL, Outcome, Plugin
from runner import Worker
from stz_client import StzClient, StzUnavailable


class Doubler(Plugin):
    name = 'double'

    def version(self):
        return {'plugin': 'double 1'}

    def run(self, documents):
        return [Outcome(SUCCESSFUL, {'twice': 2 * d['x']}) if d['x'] >= 0 else Outcome.failed('negative')
                for d in documents]


class Broken(Plugin):
    name = 'broken'

    def version(self):
        return {}

    def run(self, documents):
        raise ValueError('model exploded')


class FakeStz:
    def __init__(self, runs):
        self.runs, self.posted, self.claims = list(runs), [], []

    def claim(self, calculations, limit, worker):
        self.claims.append((calculations, limit, worker))
        handed, self.runs = self.runs[:limit], self.runs[limit:]
        return handed

    def post_result(self, run_id, lease_token, outcome):
        self.posted.append((run_id, lease_token, outcome))
        return True


def run(name, x, i):
    return {'run_id': 'r%d' % i, 'calculation': name, 'lease_token': 't%d' % i, 'input': {'x': x}}


def test_each_run_gets_its_outcome_with_provenance_extras():
    stz = FakeStz([run('double', 3, 1), run('double', -1, 2)])
    worker = Worker(stz, {'double': Doubler()}, limit=5, image='stz_inference:test')
    assert worker.run_once() == 2
    (id1, token1, ok), (id2, _, bad) = stz.posted
    assert (id1, token1, ok.status, ok.result) == ('r1', 't1', SUCCESSFUL, {'twice': 6})
    assert (bad.status, bad.message) == (FAILED, 'negative')
    assert ok.extra['batch_size'] == 2 and 'host' in ok.extra
    calculations, limit, info = stz.claims[0]
    assert (calculations, limit) == (['double'], 5)
    assert info['version'] == {'image': 'stz_inference:test', 'plugins': {'double': {'plugin': 'double 1'}}}


def test_a_plugin_exception_fails_every_run_in_the_batch_and_the_worker_carries_on():
    stz = FakeStz([run('broken', 1, 1), run('broken', 2, 2)])
    Worker(stz, {'broken': Broken()}, limit=5).run_once()
    assert [o.status for _, _, o in stz.posted] == [FAILED, FAILED]
    assert stz.posted[0][2].message == 'ValueError: model exploded'


def test_no_work_sleeps_longer_each_time_and_stz_being_down_is_not_fatal():
    class Flaky(FakeStz):
        def claim(self, *args):
            raise StzUnavailable('down')
    naps = []
    worker = Worker(Flaky([]), {'double': Doubler()}, sleep=naps.append)

    def nap(seconds):
        naps.append(seconds)
        if len(naps) == 3:
            worker.stopping = True
    worker.sleep = nap
    worker.run_forever()
    assert naps == sorted(naps) and naps[0] < naps[-1]


class FakeSession:
    def __init__(self, answers):
        self.answers, self.headers, self.calls = list(answers), {}, []

    def post(self, url, json, timeout):
        self.calls.append((url, json))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return types.SimpleNamespace(status_code=answer, text='', json=lambda: [],
                                     raise_for_status=lambda: None)


def test_the_client_retries_a_result_while_stz_is_down_and_reports_a_refusal():
    session = FakeSession([requests.ConnectionError('no route'), 503, 200])
    client = StzClient('http://web:8000/', 'secret', session=session)
    assert session.headers['Authorization'] == 'Token secret'
    assert client.post_result('r1', 't1', Outcome(SUCCESSFUL, {}), sleep=lambda s: None) is True
    assert [url for url, _ in session.calls] == ['http://web:8000/worker/runs/r1/result/'] * 3
    refused = StzClient('http://web:8000', 'secret', session=FakeSession([409]))
    assert refused.post_result('r1', 't1', Outcome(SUCCESSFUL, {})) is False
    gone = StzClient('http://web:8000', 'secret', session=FakeSession([503, 503]))
    with pytest.raises(StzUnavailable):
        gone.post_result('r1', 't1', Outcome(SUCCESSFUL, {}), retries=1, sleep=lambda s: None)

"""The inference worker (#95): claim calculation runs from STZ, run them through plug-ins, post results.

Generic: it knows nothing about SELDON. One long-running process; plug-ins load once at start (the model
stays in memory). With no work it sleeps, backing off from IDLE_MIN to IDLE_MAX seconds; STZ being down is
handled the same way, and a claimed run's lease keeps it ours meanwhile. SIGTERM (docker stop) lets the
current batch finish, then exits.

Environment:
    STZ_URL                  e.g. http://web:8000 (STZ's service on the compose network)
    STZ_WORKER_TOKEN         the DRF token of STZ's inference-worker user
    INFERENCE_CALCULATIONS   comma-separated plug-in names this worker serves, e.g. seldon
    INFERENCE_CLAIM_LIMIT    runs per claim (default 1; batches later)
    INFERENCE_IMAGE          the image tag, recorded with every run (set by compose)
"""
import logging
import os
import signal
import socket
import time

import plugins
from plugins.base import Outcome
from stz_client import StzUnavailable, StzClient

log = logging.getLogger('runner')
IDLE_MIN, IDLE_MAX = 2.0, 10.0


class Worker:

    def __init__(self, client, loaded, limit=1, image='', sleep=time.sleep):
        self.client, self.plugins, self.limit, self.image, self.sleep = client, loaded, limit, image, sleep
        self.stopping = False

    def worker_info(self):
        return {'version': {'image': self.image,
                            'plugins': {name: plugin.version() for name, plugin in self.plugins.items()}},
                'host': socket.gethostname()}

    def run_once(self):
        """One claim and its runs. Returns how many runs it handled."""
        handed = self.client.claim(sorted(self.plugins), self.limit, self.worker_info())
        for name in sorted({run['calculation'] for run in handed}):
            runs = [run for run in handed if run['calculation'] == name]
            started = time.time()
            try:
                outcomes = self.plugins[name].run([run['input'] for run in runs])
                if len(outcomes) != len(runs):
                    raise RuntimeError('%s returned %d outcomes for %d runs' % (name, len(outcomes), len(runs)))
            except Exception as e:  # the whole batch failed: say why on each run
                log.exception('%s failed on a batch of %d', name, len(runs))
                outcomes = [Outcome.failed('%s: %s' % (type(e).__name__, e)) for _ in runs]
            seconds = round(time.time() - started, 3)
            for run, outcome in zip(runs, outcomes):
                outcome.extra.setdefault('host', socket.gethostname())
                outcome.extra.setdefault('batch_size', len(runs))
                outcome.extra.setdefault('batch_seconds', seconds)
                recorded = self.client.post_result(run['run_id'], run['lease_token'], outcome)
                log.info('%s run %s: %s%s', name, run['run_id'], outcome.status, '' if recorded else ' (refused)')
        return len(handed)

    def run_forever(self):
        idle = IDLE_MIN
        while not self.stopping:
            try:
                handled = self.run_once()
            except StzUnavailable as e:
                log.warning('STZ unavailable: %s', e)
                handled = 0
            idle = IDLE_MIN if handled else min(idle * 1.5, IDLE_MAX)
            if not handled:
                self.sleep(idle)


def main():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(name)s %(levelname)s %(message)s')
    missing = [k for k in ('STZ_URL', 'STZ_WORKER_TOKEN', 'INFERENCE_CALCULATIONS') if not os.environ.get(k)]
    if missing:
        raise SystemExit('Set %s (see inference/README.md).' % ', '.join(missing))
    names = [n.strip() for n in os.environ['INFERENCE_CALCULATIONS'].split(',') if n.strip()]
    log.info('loading plug-ins: %s', ', '.join(names))
    worker = Worker(StzClient(os.environ['STZ_URL'], os.environ['STZ_WORKER_TOKEN']), plugins.load(names),
                    limit=int(os.environ.get('INFERENCE_CLAIM_LIMIT', '1')),
                    image=os.environ.get('INFERENCE_IMAGE', ''))

    def stop(signum, frame):
        log.info('stopping after the current batch')
        worker.stopping = True
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    log.info('serving %s from %s', ', '.join(names), os.environ['STZ_URL'])
    worker.run_forever()


if __name__ == '__main__':
    main()

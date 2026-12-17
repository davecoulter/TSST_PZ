"""Value-added calculation runs (#95): starting them, handing them to workers, taking their results, and
choosing which run a viewer sees. The thin row is CalculationRun; the full provenance is two JSON files
per run under settings.JOB_LOGS_DIR (see run_paths). Plan: agentic_planning/095-seldon-beta/plan.md.

Lifecycle: start() creates a READY run (or reuses an active or cached one) -> a worker's claim() takes it,
RUNNING with a lease -> finish() records SUCCESSFUL or FAILED. A lease that expires puts the run back in
line; after CALCULATION_MAX_ATTEMPTS expiries it fails. Expired leases are dealt with on each claim, so
nothing runs on a schedule.
"""
import datetime
import json
import os
import uuid
from collections import namedtuple

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from YSE_App.data import CalculationInputs
from YSE_App.models import CalculationRun, Transient

Status = CalculationRun.Status
MANIFEST_SCHEMA_VERSION = 1

# Which input kind each calculation computes from (CalculationInputs.INPUT_KINDS)
CALCULATION_INPUT_KIND = {
    CalculationRun.Calculation.SELDON: 'transient_lightcurve',
}


class NoUsableData(Exception):
    """The requester's input has no points the calculation can use."""


class RunNotFound(Exception):
    pass


class LeaseLost(Exception):
    """A result for a run the poster no longer holds: not running, lease expired, or claimed again."""


def build_input(user, transient, calculation):
    """(document, fingerprint) of `calculation`'s input for `transient`, as `user` sees it."""
    document = CalculationInputs.INPUT_KINDS[CALCULATION_INPUT_KIND[calculation]](user, transient)
    return document, CalculationInputs.fingerprint(document)


def newer_version_exists(run):
    """Whether a run of the same calculation finished later with something else (a new model or plug-in)."""
    return CalculationRun.objects.filter(
        calculation=run.calculation, status=Status.SUCCESSFUL, finished__gt=run.finished,
    ).exclude(version=run.version).exists()


# --- starting a run --------------------------------------------------------------------------------

def start(user, transient, calculation):
    """Ask for `calculation` on `transient` as `user`. Returns (run, how): how is 'created', 'active' (a
    run on the same input is already waiting or running: everyone watches that one) or 'cached' (a
    successful run on the same input with no newer version since). Raises NoUsableData.

    The transient's row is locked for the check, so two people pressing at once share one run (MySQL has
    no conditional unique constraint to say "one active run per input")."""
    with transaction.atomic():
        Transient.objects.select_for_update().filter(pk=transient.pk).first()
        document, fp = build_input(user, transient, calculation)
        if not document['points']['id']:
            raise NoUsableData('No photometry this calculation can use (%d points left out).'
                               % len(document['dropped']))
        runs = CalculationRun.objects.filter(transient=transient, calculation=calculation, input_fingerprint=fp)
        active = runs.filter(status__in=CalculationRun.ACTIVE).order_by('created_date', 'id').first()
        if active:
            return active, 'active'
        cached = runs.filter(status=Status.SUCCESSFUL).order_by('-finished', '-id').first()
        if cached and not newer_version_exists(cached):
            return cached, 'cached'
        run = CalculationRun.objects.create(
            transient=transient, calculation=calculation, input_fingerprint=fp,
            input_point_ids=document['points']['id'], created_by=user, modified_by=user)
        _write_json(run_paths(run)['input'], document)
    return run, 'created'


# --- workers ---------------------------------------------------------------------------------------

def claim(worker_user, calculations, limit, worker):
    """Hand up to `limit` runs of the given calculations to a worker. Returns [(run, input document)].

    Runs are READY, or RUNNING with an expired lease (their worker died); each gets a fresh lease and
    token. skip_locked means two workers never take the same run and neither waits on the other.
    `worker` is what the worker says about itself: {'version': {...}, 'host': '...'}."""
    now = timezone.now()
    lease = datetime.timedelta(seconds=settings.CALCULATION_LEASE_SECONDS)
    version = json.dumps(worker.get('version') or {}, sort_keys=True, separators=(',', ':'))[:512]
    claimed = []
    with transaction.atomic():
        # Expired leases on their last attempt: the run keeps failing its worker, so stop
        CalculationRun.objects.filter(
            status=Status.RUNNING, lease_until__lt=now, attempts__gte=settings.CALCULATION_MAX_ATTEMPTS,
        ).update(status=Status.FAILED, lease_until=None, lease_token=None, finished=now, modified_by=worker_user,
                 message='No worker finished it in %d attempts.' % settings.CALCULATION_MAX_ATTEMPTS)
        runs = list(CalculationRun.objects.select_for_update(skip_locked=True).filter(
            Q(status=Status.READY) | Q(status=Status.RUNNING, lease_until__lt=now),
            calculation__in=calculations,
        ).order_by('created_date', 'id')[:limit])
        for run in runs:
            run.status, run.lease_until, run.lease_token = Status.RUNNING, now + lease, uuid.uuid4()
            run.attempts += 1
            run.started, run.version, run.modified_by = now, version, worker_user
            run.save(update_fields=['status', 'lease_until', 'lease_token', 'attempts', 'started', 'version',
                                    'modified_by', 'modified_date'])
            claimed.append(run)

    handed = []
    for run in claimed:
        try:
            handed.append((run, _read_json(run_paths(run)['input'])))
        except (OSError, ValueError):  # the input file was deleted or damaged: nothing to run on
            finish(worker_user, run.run_id, run.lease_token, Status.FAILED, None,
                   'Its input file is missing or unreadable.', {})
    return handed


def finish(worker_user, run_id, lease_token, status, result, message, manifest_extra):
    """Record a worker's result. Accepted only while the poster holds the run's current lease (its token,
    unexpired), so a retry or a late duplicate can't overwrite anything. Writes the manifest."""
    if status not in (Status.SUCCESSFUL, Status.FAILED):
        raise ValueError('status must be SUCCESSFUL or FAILED')
    now = timezone.now()
    with transaction.atomic():
        run = CalculationRun.objects.select_for_update().filter(run_id=run_id).first()
        if run is None:
            raise RunNotFound(run_id)
        if (run.status != Status.RUNNING or run.lease_token is None or str(run.lease_token) != str(lease_token)
                or run.lease_until is None or run.lease_until < now):
            raise LeaseLost(run_id)
        run.status, run.result, run.message = status, result, message or ''
        run.finished, run.lease_until, run.lease_token, run.modified_by = now, None, None, worker_user
        run.save(update_fields=['status', 'result', 'message', 'finished', 'lease_until', 'lease_token',
                                'modified_by', 'modified_date'])
        _write_json(run_paths(run)['manifest'], manifest(run, manifest_extra))
    return run


# --- what a viewer sees ----------------------------------------------------------------------------

ViewerRuns = namedtuple('ViewerRuns', 'run stale active failed document fingerprint')


def viewer_runs(user, transient, calculation):
    """What the page shows `user`, built from their own input now:

    run    -- a SUCCESSFUL run on exactly this input; else the latest SUCCESSFUL run whose points the
              viewer can all still see (stale includes 'new_data'); else None. A run built on a point the
              viewer can't see is never shown to them: its result would reveal that point.
    stale  -- reasons to re-run: 'new_data', 'newer_model'
    active -- a READY or RUNNING run on this input, if any
    failed -- the latest FAILED run on this input, if newer than `run`
    """
    document, fp = build_input(user, transient, calculation)
    runs = CalculationRun.objects.filter(transient=transient, calculation=calculation)
    active = runs.filter(input_fingerprint=fp, status__in=CalculationRun.ACTIVE).order_by('created_date', 'id').first()
    shown, stale = runs.filter(input_fingerprint=fp, status=Status.SUCCESSFUL).order_by('-finished', '-id').first(), []
    if shown is None:
        visible = CalculationInputs.visible_point_ids(user, transient)
        for run in runs.filter(status=Status.SUCCESSFUL).order_by('-finished', '-id')[:20]:
            if set(run.input_point_ids) <= visible:
                shown, stale = run, ['new_data']
                break
    if shown is not None and newer_version_exists(shown):
        stale.append('newer_model')
    failed = runs.filter(input_fingerprint=fp, status=Status.FAILED).order_by('-created_date', '-id').first()
    if failed and shown and failed.created_date < shown.finished:
        failed = None
    return ViewerRuns(shown, stale, active, failed, document, fp)


# --- provenance files ------------------------------------------------------------------------------

def run_paths(run):
    """{'input', 'manifest'}: JOB_LOGS_DIR/<calculation>/<YYYY-MM-DD the run was created>/<run_id>.*.json"""
    folder = os.path.join(settings.JOB_LOGS_DIR, run.calculation, run.created_date.strftime('%Y-%m-%d'))
    return {kind: os.path.join(folder, '%s.%s.json' % (run.run_id, kind)) for kind in ('input', 'manifest')}


def manifest(run, extra):
    """The run's provenance. Keys are flat and named like future columns, so loading these files into
    tables later is mechanical. `extra` is what the worker's plug-in added (dropped bands, counts, host)."""
    def iso(moment):
        return moment.isoformat() if moment else None
    return {
        'schema_version': MANIFEST_SCHEMA_VERSION,
        'run_id': str(run.run_id),
        'calculation': run.calculation,
        'status': run.status,
        'message': run.message,
        'transient_id': run.transient_id,
        'transient_name': run.transient.name,
        'requested_by': run.created_by.username,
        'input_fingerprint': run.input_fingerprint,
        'input_schema_version': CalculationInputs.SCHEMA_VERSION,
        'input_file': os.path.basename(run_paths(run)['input']),
        'stz_code_version': stz_code_version(),
        'worker_version': json.loads(run.version) if run.version else {},
        'worker_user': run.modified_by.username,
        'created': iso(run.created_date),
        'started': iso(run.started),
        'finished': iso(run.finished),
        'attempts': run.attempts,
        'worker': extra or {},
    }


def stz_code_version():
    """The commit of the STZ checkout that's running (STZ_VERSION in the environment wins), or 'unknown'."""
    if os.environ.get('STZ_VERSION'):
        return os.environ['STZ_VERSION']
    git = os.path.join(settings.BASE_DIR, '.git')
    try:
        with open(os.path.join(git, 'HEAD')) as f:
            head = f.read().strip()
        if not head.startswith('ref: '):
            return head
        ref = head[len('ref: '):]
        if os.path.exists(os.path.join(git, ref)):
            with open(os.path.join(git, ref)) as f:
                return f.read().strip()
        with open(os.path.join(git, 'packed-refs')) as f:
            for line in f:
                if line.strip().endswith(' ' + ref):
                    return line.split()[0]
    except OSError:
        pass
    return 'unknown'


def _write_json(path, data):
    """Write whole or not at all: a temporary file, then an atomic rename."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = path + '.tmp'
    with open(temporary, 'w') as f:
        json.dump(data, f, indent=1, sort_keys=True, default=str)
    os.replace(temporary, path)


def _read_json(path):
    with open(path) as f:
        return json.load(f)

import uuid

from django.db import models

from YSE_App.models.base import BaseModel


class CalculationRun(BaseModel):
	"""
	One run of one value-added calculation (SELDON first) on one transient (#95). The thin row: what the
	site needs to show a result and to decide whether to run again. The full provenance is in two files
	per run under settings.JOB_LOGS_DIR: <run_id>.input.json (written when the run is created) and
	<run_id>.manifest.json (written when its result arrives). See CalculationService.

	created_by is the user who asked for the run (its input was built with their access); modified_by
	ends as the worker service user. Workers claim runs through /worker/claim/ and post results to
	/worker/runs/<run_id>/result/, holding a lease while they work (lease_until, lease_token).
	"""

	class Calculation(models.TextChoices):
		SELDON = 'seldon', 'SELDON'

	class Status(models.TextChoices):
		# The names of Django 6's task framework, so moving to it later is a swap
		READY = 'READY', 'ready'
		RUNNING = 'RUNNING', 'running'
		SUCCESSFUL = 'SUCCESSFUL', 'successful'
		FAILED = 'FAILED', 'failed'

	ACTIVE = (Status.READY, Status.RUNNING)

	run_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
	transient = models.ForeignKey('YSE_App.Transient', on_delete=models.CASCADE, related_name='calculation_runs')
	calculation = models.CharField(max_length=32, choices=Calculation.choices)
	status = models.CharField(max_length=16, choices=Status.choices, default=Status.READY, db_index=True)
	# SHA-256 of the input document's points: the same data gives the same fingerprint for any user
	input_fingerprint = models.CharField(max_length=64, db_index=True)
	# The TransientPhotData ids the input used, so the page can check a viewer still sees them all
	input_point_ids = models.JSONField(default=list, blank=True)
	# What produced the result, as the worker reported it (canonical JSON), filled on claim
	version = models.CharField(max_length=512, blank=True, default='')
	# Groups runs queued together (batches come later)
	batch = models.UUIDField(null=True, blank=True, db_index=True)
	lease_until = models.DateTimeField(null=True, blank=True)
	lease_token = models.UUIDField(null=True, blank=True)
	attempts = models.PositiveSmallIntegerField(default=0)
	message = models.TextField(blank=True, default='')
	# Unstructured while the team iterates on what each calculation returns
	result = models.JSONField(null=True, blank=True)
	started = models.DateTimeField(null=True, blank=True)
	finished = models.DateTimeField(null=True, blank=True)

	class Meta:
		ordering = ('-created_date', 'id')
		indexes = [models.Index(fields=['transient', 'calculation', 'status'])]
		permissions = [
			('work_calculations', 'Can claim calculation runs and post their results (worker service users)'),
		]

	def __str__(self):
		return '%s on %s (%s)' % (self.get_calculation_display(), self.transient.name, self.status)

# Tests for #95 parts 2 and 4: value-added calculation runs. The input document, starting a run (reuse and
# cache), workers claiming with leases, results, what a viewer sees, the worker endpoints, two people
# pressing "run" at once, and the Modeling tab's views.
import datetime
import os
import shutil
import tempfile
import threading
from unittest import mock

from django.contrib.auth.models import Group, User
from django.db import connection
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from .data import CalculationInputs, CalculationService
from .models import CalculationRun, DataQuality, Transient, TransientPhotometry, TransientStatus
from .test_usable_points import RomanFixture

SELDON = CalculationRun.Calculation.SELDON
Status = CalculationRun.Status
WORKER = {'version': {'plugin': 'seldon 1', 'weights': 'rev-a'}, 'host': 'test'}


class CalculationFixture(RomanFixture):
	"""A Roman transient with a usable light curve, a worker service user, and a temporary JOB_LOGS_DIR."""

	@classmethod
	def setUpTestData(cls):
		super().setUpTestData()
		cls.worker = User.objects.create_user('inference-worker', password='unused')
		cls.worker.groups.add(Group.objects.get(name='Calculation Workers'))  # created by migration 0016
		cls.viewer = User.objects.create_user('second_viewer', password='pw')

	def setUp(self):
		self.job_logs = tempfile.mkdtemp()
		self.addCleanup(shutil.rmtree, self.job_logs, ignore_errors=True)
		patcher = override_settings(JOB_LOGS_DIR=self.job_logs)
		patcher.enable()
		self.addCleanup(patcher.disable)
		self.points = [self.point(day=d, flux=f, flux_err=e, zp=31.4) for d, f, e in
		               ((0, 171.0, 40.3), (5, 397.5, 42.5), (10, -11.6, 65.8))]

	def start(self, user=None):
		return CalculationService.start(user or self.user, self.transient, SELDON)

	def claim(self, limit=1, worker=WORKER):
		return CalculationService.claim(self.worker, [SELDON], limit, worker)

	def succeed(self, result=None, worker=WORKER):
		[(run, _)] = self.claim(worker=worker)
		return CalculationService.finish(self.worker, run.run_id, run.lease_token, Status.SUCCESSFUL,
		                                 result or {'redshift': 0.5}, '', {'host': 'test'})


class InputDocumentTests(CalculationFixture, TestCase):

	def test_the_document_has_the_usable_fluxes_in_time_order_and_says_what_it_left_out(self):
		late_first = self.point(day=-3, flux=50.0, flux_err=10.0)  # no zp: inferred from the set and band
		mag_only = self.point(day=1, mag=24.0, mag_err=0.1)
		flagged = self.point(day=2, flux=60.0, flux_err=10.0, zp=31.4)
		flagged.data_quality.add(DataQuality.objects.create(name='Bad', **self.audit))
		document = CalculationInputs.transient_lightcurve(self.user, self.transient)
		points = document['points']
		self.assertEqual(points['id'], [late_first.id] + [p.id for p in self.points])
		self.assertEqual(points['zp_flag'][0], 'zp_inferred')
		self.assertEqual(points['band'][0], 'F062')
		self.assertEqual(points['instrument'][0], 'WFI')
		self.assertAlmostEqual(points['mjd'][1] - points['mjd'][0], 3.0)
		self.assertEqual(document['dropped'], [{'id': mag_only.id, 'reason': 'magnitude only (no flux)'}])
		self.assertIsNone(document['transient']['redshift'])  # -99 isn't a redshift

	def test_the_fingerprint_depends_on_the_data_not_the_user(self):
		mine = CalculationInputs.fingerprint(CalculationInputs.transient_lightcurve(self.user, self.transient))
		theirs = CalculationInputs.fingerprint(CalculationInputs.transient_lightcurve(self.viewer, self.transient))
		self.assertEqual(mine, theirs)
		self.point(day=20, flux=80.0, flux_err=20.0, zp=31.4)
		self.assertNotEqual(mine, CalculationInputs.fingerprint(
			CalculationInputs.transient_lightcurve(self.user, self.transient)))


class StartTests(CalculationFixture, TestCase):

	def test_starting_creates_a_ready_run_and_writes_its_input(self):
		run, how = self.start()
		self.assertEqual((how, run.status, run.created_by), ('created', Status.READY, self.user))
		self.assertEqual(run.input_point_ids, [p.id for p in self.points])
		self.assertTrue(os.path.exists(CalculationService.run_paths(run)['input']))

	def test_pressing_again_reuses_the_active_run(self):
		run, _ = self.start()
		self.assertEqual(self.start(self.viewer), (run, 'active'))

	def test_a_finished_run_on_the_same_input_is_reused(self):
		self.start()
		done = self.succeed()
		self.assertEqual(self.start(), (done, 'cached'))

	def test_new_data_or_a_newer_model_runs_again(self):
		self.start()
		self.succeed()
		self.point(day=20, flux=80.0, flux_err=20.0, zp=31.4)
		self.assertEqual(self.start()[1], 'created')

	def test_a_newer_model_on_another_transient_makes_a_finished_run_stale(self):
		self.start()
		old = self.succeed()
		other = self.make_transient('AT2026other')
		self.point(flux=10.0, flux_err=1.0, zp=31.4, photometry=self.make_photometry(other))
		CalculationService.start(self.user, other, SELDON)
		self.succeed(worker={'version': {'plugin': 'seldon 2'}})
		run, how = self.start()
		self.assertEqual(how, 'created')
		self.assertNotEqual(run, old)

	def test_no_usable_points_starts_nothing(self):
		empty = self.make_transient('AT2026empty')
		self.point(mag=24.0, mag_err=0.1, photometry=self.make_photometry(empty))
		with self.assertRaises(CalculationService.NoUsableData):
			CalculationService.start(self.user, empty, SELDON)
		self.assertFalse(CalculationRun.objects.filter(transient=empty).exists())


class ClaimAndFinishTests(CalculationFixture, TestCase):

	def test_a_claim_hands_over_the_input_with_a_lease(self):
		run, _ = self.start()
		[(claimed, document)] = self.claim()
		self.assertEqual(claimed, run)
		self.assertEqual((claimed.status, claimed.attempts, claimed.modified_by), (Status.RUNNING, 1, self.worker))
		self.assertIsNotNone(claimed.lease_token)
		self.assertIn('"weights":"rev-a"', claimed.version)
		self.assertEqual(document['points']['id'], run.input_point_ids)
		self.assertEqual(self.claim(), [])  # nothing else waiting

	def test_claims_take_at_most_limit_runs_oldest_first(self):
		first, _ = self.start()
		for name in ('AT2026b', 'AT2026c'):
			other = self.make_transient(name)
			self.point(flux=10.0, flux_err=1.0, zp=31.4, photometry=self.make_photometry(other))
			CalculationService.start(self.user, other, SELDON)
		handed = self.claim(limit=2)
		self.assertEqual(len(handed), 2)
		self.assertEqual(handed[0][0], first)

	def test_an_expired_lease_goes_back_in_line_with_a_new_token(self):
		self.start()
		[(run, _)] = self.claim()
		CalculationRun.objects.filter(pk=run.pk).update(lease_until=timezone.now() - datetime.timedelta(seconds=1))
		[(again, _)] = self.claim()
		self.assertEqual((again.pk, again.attempts), (run.pk, 2))
		self.assertNotEqual(again.lease_token, run.lease_token)
		with self.assertRaises(CalculationService.LeaseLost):  # the first worker's late result
			CalculationService.finish(self.worker, run.run_id, run.lease_token, Status.SUCCESSFUL, {}, '', {})

	@override_settings(CALCULATION_MAX_ATTEMPTS=2)
	def test_a_run_that_keeps_losing_its_worker_fails(self):
		self.start()
		[(run, _)] = self.claim()
		CalculationRun.objects.filter(pk=run.pk).update(
			attempts=2, lease_until=timezone.now() - datetime.timedelta(seconds=1))
		self.assertEqual(self.claim(), [])
		run.refresh_from_db()
		self.assertEqual(run.status, Status.FAILED)
		self.assertIn('2 attempts', run.message)

	def test_a_run_whose_input_file_is_gone_fails(self):
		run, _ = self.start()
		os.remove(CalculationService.run_paths(run)['input'])
		self.assertEqual(self.claim(), [])
		run.refresh_from_db()
		self.assertEqual((run.status, run.message), (Status.FAILED, 'Its input file is missing or unreadable.'))

	def test_a_result_is_recorded_with_its_manifest(self):
		self.start()
		run = self.succeed({'redshift': 0.7})
		self.assertEqual((run.status, run.result, run.lease_token), (Status.SUCCESSFUL, {'redshift': 0.7}, None))
		manifest = CalculationService._read_json(CalculationService.run_paths(run)['manifest'])
		self.assertEqual(manifest['run_id'], str(run.run_id))
		self.assertEqual(manifest['requested_by'], self.user.username)
		self.assertEqual(manifest['worker_version'], WORKER['version'])
		self.assertEqual(manifest['worker'], {'host': 'test'})
		self.assertEqual(manifest['input_fingerprint'], run.input_fingerprint)

	def test_results_need_the_current_lease(self):
		self.start()
		[(run, _)] = self.claim()
		with self.assertRaises(CalculationService.LeaseLost):
			CalculationService.finish(self.worker, run.run_id, 'not-the-token', Status.SUCCESSFUL, {}, '', {})
		CalculationService.finish(self.worker, run.run_id, run.lease_token, Status.FAILED, None, 'model error', {})
		with self.assertRaises(CalculationService.LeaseLost):  # already finished
			CalculationService.finish(self.worker, run.run_id, run.lease_token, Status.SUCCESSFUL, {}, '', {})


class ViewerTests(CalculationFixture, TestCase):

	def test_a_run_on_the_viewers_own_input_is_shown(self):
		self.start()
		done = self.succeed()
		seen = CalculationService.viewer_runs(self.viewer, self.transient, SELDON)
		self.assertEqual((seen.run, seen.stale, seen.active, seen.failed), (done, [], None, None))

	def test_new_data_shows_the_last_run_with_a_reason_to_rerun(self):
		self.start()
		done = self.succeed()
		self.point(day=20, flux=80.0, flux_err=20.0, zp=31.4)
		seen = CalculationService.viewer_runs(self.user, self.transient, SELDON)
		self.assertEqual((seen.run, seen.stale), (done, ['new_data']))

	def test_a_run_on_points_the_viewer_cant_see_is_not_shown(self):
		private = Group.objects.create(name='Private team')
		self.user.groups.add(private)
		hidden = TransientPhotometry.objects.create(transient=self.transient, instrument=self.wfi,
		                                            obs_group=self.group, **self.audit)
		hidden.groups.add(private)
		self.point(day=30, flux=90.0, flux_err=10.0, zp=31.4, photometry=hidden)
		self.start()  # as a member: the input includes the private point
		self.succeed()
		seen = CalculationService.viewer_runs(self.viewer, self.transient, SELDON)
		self.assertIsNone(seen.run)

	def test_a_newer_model_is_a_reason_to_rerun(self):
		self.start()
		done = self.succeed()
		other = self.make_transient('AT2026newer')
		self.point(flux=10.0, flux_err=1.0, zp=31.4, photometry=self.make_photometry(other))
		CalculationService.start(self.user, other, SELDON)
		self.succeed(worker={'version': {'plugin': 'seldon 2'}})
		seen = CalculationService.viewer_runs(self.user, self.transient, SELDON)
		self.assertEqual((seen.run, seen.stale), (done, ['newer_model']))

	def test_an_active_run_and_a_later_failure_are_reported(self):
		run, _ = self.start()
		self.assertEqual(CalculationService.viewer_runs(self.user, self.transient, SELDON).active, run)
		[(claimed, _)] = self.claim()
		CalculationService.finish(self.worker, claimed.run_id, claimed.lease_token, Status.FAILED, None, 'boom', {})
		seen = CalculationService.viewer_runs(self.user, self.transient, SELDON)
		self.assertEqual((seen.run, seen.active, seen.failed), (None, None, claimed))


class WorkerEndpointTests(CalculationFixture, TestCase):

	def setUp(self):
		super().setUp()
		self.api = APIClient()
		self.api.credentials(HTTP_AUTHORIZATION='Token ' + Token.objects.create(user=self.worker).key)

	def claim_body(self, **changes):
		body = {'calculations': [SELDON], 'limit': 1, 'worker': WORKER}
		body.update(changes)
		return body

	def test_workers_claim_and_post_a_result(self):
		self.start()
		response = self.api.post(reverse('worker_claim'), self.claim_body(), format='json')
		self.assertEqual(response.status_code, 200)
		[handed] = response.json()
		self.assertEqual(handed['input']['input_kind'], 'transient_lightcurve')
		response = self.api.post(reverse('worker_result', args=[handed['run_id']]),
		                         {'lease_token': handed['lease_token'], 'status': 'SUCCESSFUL',
		                          'result': {'redshift': 0.4}, 'manifest': {'host': 'test'}}, format='json')
		self.assertEqual((response.status_code, response.json()['status']), (200, 'SUCCESSFUL'))
		self.assertEqual(CalculationRun.objects.get(run_id=handed['run_id']).result, {'redshift': 0.4})

	def test_no_work_is_an_empty_list(self):
		response = self.api.post(reverse('worker_claim'), self.claim_body(), format='json')
		self.assertEqual((response.status_code, response.json()), (200, []))

	def test_only_the_worker_token_gets_in(self):
		url = reverse('worker_claim')
		self.assertEqual(APIClient().post(url, self.claim_body(), format='json').status_code, 401)
		someone = APIClient()
		someone.credentials(HTTP_AUTHORIZATION='Token ' + Token.objects.create(user=self.viewer).key)
		self.assertEqual(someone.post(url, self.claim_body(), format='json').status_code, 403)
		logged_in = APIClient()
		logged_in.force_login(self.viewer)  # a browser session isn't accepted here at all
		self.assertEqual(logged_in.post(url, self.claim_body(), format='json').status_code, 401)

	def test_bad_requests_are_refused_cleanly(self):
		url = reverse('worker_claim')
		for body in (self.claim_body(calculations=[]), self.claim_body(calculations=['rail']),
		             self.claim_body(limit=0), self.claim_body(limit='2'), self.claim_body(worker=[])):
			self.assertEqual(self.api.post(url, body, format='json').status_code, 400, body)
		run, _ = self.start()
		result_url = reverse('worker_result', args=[run.run_id])
		self.assertEqual(self.api.post(result_url, {'status': 'DONE'}, format='json').status_code, 400)
		self.assertEqual(self.api.post(result_url, {'status': 'SUCCESSFUL', 'lease_token': 'x'},
		                               format='json').status_code, 409)
		missing = reverse('worker_result', args=['00000000-0000-0000-0000-000000000000'])
		self.assertEqual(self.api.post(missing, {'status': 'FAILED'}, format='json').status_code, 404)

	def test_runs_are_not_in_the_public_api(self):
		self.assertTrue(reverse('worker_claim').startswith('/worker/'))
		browser = APIClient()
		browser.force_login(self.user)
		self.assertNotIn('calculation', browser.get('/api/', format='json').content.decode().lower())


SELDON_WORKER = {'version': {'image': 'stz_inference:test', 'plugins': {'seldon': {
	'plugin': 'seldon-plugin 1', 'seldon_ref': 'v1.3.0', 'model_config': 'ModularSELDON_test_config',
	'weights_revision': 'a779d75bf754e60779bb4264b66bda244d805d40'}}}, 'host': 'test'}
CLASSES = ['CART', 'ILOT', 'KN', 'PISN', 'SLSN', 'SNII', 'SNIIb', 'SNIIn', 'SNIa', 'SNIax', 'SNIb/c', 'TDE']
SELDON_RESULT = {
	'class_probs': dict({c: 0.02 for c in CLASSES}, SNIa=0.6, SNIax=0.12, CART=0.08),
	'redshift': 0.264,
	'forecast': {'zp': 27.5, 'bands': {'F062': {'mjd': [61316.0, 61321.0, 61326.0], 'flux': [5.0, 12.0, 4.0],
	                                            'flux_err': [1.0, 1.5, 1.2]}}},
	'embedding': [0.1, -0.2, 0.3, 0.0, 0.5, -0.4],
	'points_used': 3,
	'warnings': ['Too few points for a useful fit (3; SELDON needs at least 1, and works best with 5 or more).'],
}


class ModelingViewTests(CalculationFixture, TestCase):

	def setUp(self):
		super().setUp()
		self.client.force_login(self.user)
		self.start_url = reverse('calculation_start', args=[self.transient.id, SELDON])
		self.status_url = reverse('calculation_status', args=[self.transient.id, SELDON])
		self.fragment_url = reverse('modeling_fragment', args=[self.transient.id])

	def fragment(self):
		response = self.client.get(self.fragment_url)
		self.assertEqual(response.status_code, 200)
		return response.content.decode()

	def test_the_views_need_a_login(self):
		self.client.logout()
		for response in (self.client.post(self.start_url), self.client.get(self.status_url),
		                 self.client.get(self.fragment_url)):
			self.assertEqual(response.status_code, 302)
		self.assertFalse(CalculationRun.objects.exists())

	def test_pressing_run_starts_one_run_and_status_follows_it(self):
		first = self.client.post(self.start_url).json()
		self.assertEqual((first['how'], first['status']), ('created', 'READY'))
		self.assertEqual(self.client.post(self.start_url).json()['how'], 'active')
		self.assertEqual(self.client.get(self.status_url).json(), {'active': True, 'status': 'READY'})
		self.succeed(SELDON_RESULT, worker=SELDON_WORKER)
		self.assertEqual(self.client.get(self.status_url).json(), {'active': False, 'status': None})
		self.assertEqual(self.client.post(self.start_url).json()['how'], 'cached')

	def test_bad_requests_answer_cleanly(self):
		self.assertEqual(self.client.get(self.start_url).status_code, 405)
		self.assertEqual(self.client.post(reverse('calculation_start', args=[self.transient.id, 'nope'])).status_code, 404)
		self.assertEqual(self.client.post(reverse('calculation_start', args=[999999, SELDON])).status_code, 404)
		self.assertEqual(self.client.get(reverse('modeling_fragment', args=[999999])).status_code, 404)
		empty = self.make_transient('AT2026empty')
		response = self.client.post(reverse('calculation_start', args=[empty.id, SELDON]))
		self.assertEqual(response.status_code, 400)
		self.assertIn('No photometry', response.json()['error'])
		self.assertIn('No photometry SELDON can use', self.client.get(reverse('modeling_fragment', args=[empty.id])).content.decode())

	def test_before_any_run_the_tab_offers_the_button(self):
		html = self.fragment()
		self.assertIn('Run SELDON (beta)', html)
		self.assertIn('No SELDON result for this transient yet', html)
		self.assertNotIn('data-active', html)

	def test_an_active_run_is_marked_for_polling(self):
		self.client.post(self.start_url)
		html = self.fragment()
		self.assertIn('data-active="1"', html)
		self.assertIn('Run ready', html)

	def test_a_result_shows_the_plots_classes_redshift_model_and_warnings(self):
		self.start()
		self.succeed(SELDON_RESULT, worker=SELDON_WORKER)
		html = self.fragment()
		self.assertIn('Bokeh', html)  # the plots' script
		self.assertLess(html.index('SNIa'), html.index('SNIax'))  # top classes, most likely first
		self.assertIn('0.600', html)
		self.assertIn('0.264', html)
		self.assertIn('ModularSELDON_test_config @ a779d75, code v1.3.0', html)
		self.assertIn('Too few points', html)
		self.assertIn('beta', html)
		self.assertNotIn('New data since this run', html)

	def test_new_data_and_failures_are_told(self):
		self.start()
		self.succeed(SELDON_RESULT, worker=SELDON_WORKER)
		self.point(day=20, flux=80.0, flux_err=20.0, zp=31.4)
		self.start()
		[(claimed, _)] = self.claim()
		CalculationService.finish(self.worker, claimed.run_id, claimed.lease_token, Status.FAILED, None, 'boom', {})
		html = self.fragment()
		self.assertIn('New data since this run', html)
		self.assertIn('The last run failed: boom', html)
		self.assertIn('SNIa', html)  # the earlier result is still shown

	def test_the_tab_is_on_the_transient_page(self):
		for name in ('Following', 'Watch', 'Interesting', 'Ignore'):  # the legacy transient page needs them
			TransientStatus.objects.get_or_create(name=name, defaults=self.audit)
		html = self.client.get(reverse('transient_detail', args=[self.transient.slug])).content.decode()
		self.assertIn('href="#modeling_tab"', html)
		self.assertIn(self.fragment_url, html)


class ConcurrentStartTests(RomanFixture, TransactionTestCase):
	"""Two people press "run" on the same transient at once. Each start() runs in its own thread, so its own
	MySQL connection and transaction, with real row locks: the first holds the transient's lock while the
	second starts, so the second waits, then finds the first's run."""
	serialized_rollback = True  # restore what migrations put in the database for the tests that follow

	def setUp(self):
		self.setUpTestData()  # TransactionTestCase doesn't call it
		self.job_logs = tempfile.mkdtemp()
		self.addCleanup(shutil.rmtree, self.job_logs, ignore_errors=True)
		self.point(flux=171.0, flux_err=40.3, zp=31.4)

	def test_two_presses_at_once_make_one_run(self):
		first_has_lock, release_first = threading.Event(), threading.Event()
		outcomes = {}
		real_build = CalculationService.build_input

		def build_input(user, transient, calculation):
			# called inside start's transaction, after the transient's row is locked
			if threading.current_thread().name == 'first':
				first_has_lock.set()
				release_first.wait(10)
			return real_build(user, transient, calculation)

		def press():
			try:
				transient = Transient.objects.get(pk=self.transient.pk)
				outcomes[threading.current_thread().name] = CalculationService.start(self.user, transient, SELDON)
			finally:
				connection.close()

		with override_settings(JOB_LOGS_DIR=self.job_logs), \
				mock.patch.object(CalculationService, 'build_input', side_effect=build_input):
			first = threading.Thread(target=press, name='first')
			second = threading.Thread(target=press, name='second')
			first.start()
			self.assertTrue(first_has_lock.wait(10))
			second.start()
			second.join(0.5)
			self.assertTrue(second.is_alive())  # waiting on the row lock
			release_first.set()
			first.join(10)
			second.join(10)

		self.assertEqual(CalculationRun.objects.count(), 1)
		self.assertEqual(outcomes['first'][1], 'created')
		self.assertEqual(outcomes['second'], (outcomes['first'][0], 'active'))

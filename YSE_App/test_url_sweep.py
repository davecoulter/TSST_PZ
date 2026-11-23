"""The URL sweeps (#86, phase 2 part 4): every URL the project routes, logged in and logged out.

Logged in, as a user outside group A: every URL, with its arguments pointing at a secret transient in
group A (unreported, with its own coordinates, host, photometry, spectrum, comment, follow-up and
observing resource), must not contain the secret's name, slug, coordinates or host. A page that fails
on the fixture (5xx) isn't tested by that, so it must be listed in SKIP with a reason.

Logged out: every URL must ask for a login (a redirect to the login page, or 401/403; 405 for a wrong
method), except the pages in PUBLIC.

This is what stops a new page from skipping the visibility rule unnoticed: a new URL is swept
automatically, and one that can't be built from ARGS fails until it gets a value or a reason.
"""
import datetime
import socket
import uuid
from unittest import mock

from django.contrib.auth.models import Group, User
from django.urls import NoReverseMatch, URLPattern, URLResolver, get_resolver, reverse

from .models import (ClassicalObservingDate, ClassicalNightType, ClassicalResource, FollowupStatus, Host, Log,
			         ToOResource, Transient, TransientFollowup, TransientPhotData, TransientPhotometry,
			         TransientSpecData, TransientSpectrum, TransientStatus, UserQuery)
from .test_visibility import UTC, VisibilityTestBase

SECRET_RA, SECRET_DEC = 211.1234567, -33.6543210

# Pages anyone may open logged out (plan, open question 1 and part 3a).
PUBLIC = {
	'index',  # the landing page; logged in, it redirects to the dashboard
	'auth_login', 'auth_logout',
	'logout',  # the API browser's and the admin's logout pages: logging out needs no login, shows nothing
	'survey', 'news', 'team', 'contact', 'acknowledgements',  # static pages, no data (Dave: metadata)
	'api-root', 'schema',  # the API's list of endpoints and its schema; no data without credentials
}

# URLs the logged-in sweep can't meaningfully test, with the reason. Everything else is checked.
EXPLORER_DB = ('runs saved SQL on the `explorer` connection, which the test database lacks; its rows go '
               'through TransientService.filter_query_results (ListsTests); checked on the production restore')
SKIP = {
	'box_search': EXPLORER_DB,
	'query_api': EXPLORER_DB,
	'download_bulk_photometry': EXPLORER_DB,
	'add_transient': 'upload endpoint, a JSON POST only (a GET without a body fails); uploads are phase 3',
	'add_transient_phot': 'upload endpoint, a JSON POST only (a GET without a body fails); uploads are phase 3',
}

# Query strings some URLs need. The search is by the secret's coordinates, so a result would show its name.
QUERY = {
	'search': '?q=%.7f %.7f' % (SECRET_RA, SECRET_DEC),
}


def walk(patterns, namespace=''):
	"""(full name, pattern) for every named URL, admin and the API router included."""
	for p in patterns:
		if isinstance(p, URLResolver):
			ns = p.namespace and (namespace + p.namespace + ':') or namespace
			yield from walk(p.url_patterns, ns)
		elif isinstance(p, URLPattern) and p.name:
			yield namespace + p.name, p


def argument_names(pattern):
	"""The named arguments a URL pattern takes (regex groups or path converters)."""
	regex = pattern.pattern.regex
	return list(regex.groupindex)


class UrlSweepTests(VisibilityTestBase):

	@classmethod
	def setUpTestData(cls):
		super().setUpTestData()
		status = TransientStatus.objects.get_or_create(name='New', defaults=cls.audit)[0]
		for name in ('Following', 'FollowupRequested', 'Watch', 'Interesting', 'Ignore'):  # pages need them
			TransientStatus.objects.get_or_create(name=name, defaults=cls.audit)
		cls.secret_host = Host.objects.create(name='zz_secret_host', ra=SECRET_RA + 0.0004, dec=SECRET_DEC, **cls.audit)
		cls.secret = Transient.objects.create(name='zz_secret_a', ra=SECRET_RA, dec=SECRET_DEC, status=status,
			                                  obs_group=cls.survey, host=cls.secret_host,
			                                  disc_date=datetime.datetime(2026, 1, 1, tzinfo=UTC), **cls.audit)
		cls.secret.groups.set([cls.group_a])
		phot = TransientPhotometry.objects.create(transient=cls.secret, instrument=cls.nircam, obs_group=cls.survey, **cls.audit)
		phot.groups.set([cls.group_a])
		TransientPhotData.objects.create(photometry=phot, band=cls.band, obs_date=datetime.datetime(2026, 1, 2, tzinfo=UTC),
			                             mag=21.0, mag_err=0.1, **cls.audit)
		cls.secret_spectrum = TransientSpectrum.objects.create(
			transient=cls.secret, instrument=cls.nircam, obs_group=cls.survey, ra=SECRET_RA, dec=SECRET_DEC,
			obs_date=datetime.datetime(2026, 1, 3, tzinfo=UTC), **cls.audit)
		cls.secret_spectrum.groups.set([cls.group_a])
		for i in range(50):
			TransientSpecData.objects.create(spectrum=cls.secret_spectrum, wavelength=10000.0 + 200 * i,
			                                 flux=1e-17 * (1 + i % 5), **cls.audit)
		comment = Log.objects.create(transient=cls.secret, comment='zz_secret comment', **cls.audit)
		comment.groups.set([cls.group_a])
		start = datetime.datetime(2026, 1, 1, tzinfo=UTC)
		cls.too = ToOResource.objects.create(telescope=cls.nircam.telescope, begin_date_valid=start,
			                                 end_date_valid=start + datetime.timedelta(days=3650), **cls.audit)
		cls.too.groups.set([cls.group_a])
		classical = ClassicalResource.objects.create(telescope=cls.nircam.telescope, begin_date_valid=start,
			                                         end_date_valid=start + datetime.timedelta(days=3650), **cls.audit)
		classical.groups.set([cls.group_a])
		night_type = ClassicalNightType.objects.get_or_create(name='Full', defaults=cls.audit)[0]
		cls.night = ClassicalObservingDate.objects.create(resource=classical, night_type=night_type, obs_date=start,
			                                              **cls.audit)
		followup_status = FollowupStatus.objects.get_or_create(name='Requested', defaults=cls.audit)[0]
		cls.secret_followup = TransientFollowup.objects.create(
			transient=cls.secret, status=followup_status, too_resource=cls.too, classical_resource=classical,
			valid_start=start, valid_stop=start + datetime.timedelta(days=3650), **cls.audit)
		cls.secret_followup.groups.set([cls.group_a])
		cls.query = UserQuery.objects.create(user=cls.user_a, python_query='latest', **cls.audit)

		ra, dec = cls.secret.CoordString()
		# what must never reach an outsider: the name, slug, coordinates (as the pages print them) and host
		cls.secrets = ['zz_secret', cls.secret.slug, '211.123', '-33.654', ra, dec, ra.replace(':', ' '),
			           dec.replace(':', ' ')]

	def args(self):
		"""A value for each URL argument name, pointing at the secret where it can."""
		telescope = self.nircam.telescope
		return {
			'slug': self.secret.slug, 'transient_name': self.secret.name, 'transient_id': self.secret.pk,
			'followup_id': self.secret_followup.pk, 'spec_id': self.secret_spectrum.pk,
			'obs_id': self.night.pk, 'too_id': self.too.pk, 'telescope_id': telescope.pk,
			'telescope': telescope.name.replace(' ', '_'), 'obs_date': '2026-01-01', 'pi_name': 'None',
			'salt2fit': '0', 'ndays': '100000',
			'ra': '%.6f' % SECRET_RA, 'dec': '%.6f' % SECRET_DEC, 'sep': '1.0', 'radius': '1.0',
			'ra_width': '1.0', 'dec_width': '1.0',
			'status_or_query_name': 'New', 'query_name': 'latest', 'query_title': 'latest',
			'query_id': self.query.pk, 'status_id': TransientStatus.objects.get(name='Following').pk,
			'pk': self.query.pk, 'id': self.secret.pk, 'object_id': self.secret.pk, 'format': 'json',
			'batch': uuid.uuid4(), 'uidb64': 'x', 'token': 'x', 'connection': 'default',
			'app_label': 'YSE_App', 'model_name': 'transient', 'content_type_id': '1', 'url': 'x',
			'msb': 'x', 'field_name': 'x', 'snid': 'x', 'ra_min_hour': '0', 'ra_max_hour': '24', 'min_mag': '30',
			'field_to_drop': 'x', 'field_to_add': 'x', 'ra_to_add': '0', 'dec_to_add': '0',
		}

	def urls(self):
		"""(name, url) for every named URL, built from args(); unbuildable names are reported."""
		values, built, missing = self.args(), [], []
		for name, pattern in walk(get_resolver().url_patterns):
			names = argument_names(pattern)
			if any(n not in values for n in names):
				missing.append((name, [n for n in names if n not in values]))
				continue
			try:
				kwargs = {n: values[n] for n in names}
				built.append((name, reverse(name, kwargs=kwargs), kwargs))
			except NoReverseMatch:
				missing.append((name, 'no reverse'))
		return built, missing

	def fetch(self, url):
		"""GET `url`; no connection leaves the test (PS1, TNS, ...)."""
		def refuse(*args, **kwargs):
			raise OSError('the URL sweep makes no outside connection')
		with mock.patch.object(socket, 'create_connection', refuse):
			return self.client.get(url)

	@staticmethod
	def cause(response):
		"""Where a 500 came from: the exception and the last line of our code it passed through."""
		import traceback
		if not getattr(response, 'exc_info', None):
			return ''
		kind, error, tb = response.exc_info
		ours = [f for f in traceback.extract_tb(tb) if '/app/' in f.filename]
		where = '%s:%s' % (ours[-1].filename.replace('/app/', ''), ours[-1].lineno) if ours else '?'
		return '%s: %s at %s' % (kind.__name__, str(error)[:120], where)

	@staticmethod
	def body(response):
		if getattr(response, 'streaming', False):
			return b''.join(response.streaming_content).decode('utf-8', 'ignore')
		return response.content.decode('utf-8', 'ignore')

	def test_every_url_can_be_built(self):
		_, missing = self.urls()
		self.assertEqual([m for m in missing if m[0] not in SKIP], [], 'add an argument value to args() or a reason to SKIP')

	def test_logged_in_no_url_shows_an_outsider_the_secret(self):
		self.client.raise_request_exception = False
		self.client.force_login(self.user_b)
		leaks, errors = [], []
		built, _ = self.urls()
		for name, url, kwargs in built:
			if name in SKIP:
				continue
			response = self.fetch(url + QUERY.get(name, ''))
			if response.status_code >= 500:
				errors.append((name, url, response.status_code, self.cause(response)))
				continue
			text = self.body(response)
			# what the user sent, echoed back, isn't a leak: the coordinates a search asked for (a box
			# search answers 'requested ra'), and on a 404 (the same page as for a name that doesn't
			# exist) anything in the URL
			for key, value in kwargs.items():
				if key in ('ra', 'dec') or response.status_code == 404:
					text = text.replace(str(value), '')
			if name in QUERY:  # the query echoed back, e.g. in the table's sort and page links
				for value in QUERY[name][3:].split():
					text = text.replace(value, '')
			found = [s for s in self.secrets if s in text]
			if found:
				leaks.append((name, url, response.status_code, found))
		self.assertEqual(leaks, [], 'pages that show the secret to an outsider')
		self.maxDiff = None
		self.assertEqual(errors, [], 'pages that fail on the fixture: fix the fixture, or list them in SKIP with a reason')

	def test_the_owner_does_see_the_secret(self):
		"""The sweep's own check: on the pages that show it, the secret is found for its owner."""
		self.client.force_login(self.user_a)
		for name in ('transient_detail', 'download_data'):
			text = self.body(self.fetch(reverse(name, kwargs={'slug': self.secret.slug})))
			self.assertIn('zz_secret_a', text, name)

	def test_logged_out_every_url_asks_for_a_login(self):
		self.client.raise_request_exception = False
		self.client.logout()
		open_urls = []
		built, _ = self.urls()
		for name, url, _ in built:
			if name.split(':')[-1] in PUBLIC:
				continue
			response = self.fetch(url)
			# a login redirect, 401/403 (or 405, a method refused before anything is read), or a page that
			# is a login form with nothing else of ours (Explorer renders its own, with a 200)
			login_form = response.status_code == 200 and 'type="password"' in self.body(response) and \
				not any(secret in self.body(response) for secret in self.secrets)
			asks = response.status_code in (401, 403, 405) or login_form or (
				response.status_code == 302 and 'login' in response.get('Location', ''))
			if not asks:
				open_urls.append((name, url, response.status_code))
		self.maxDiff = None
		self.assertEqual(open_urls, [], 'URLs that answer without a login')


class PartFourFixesTests(VisibilityTestBase):
	"""Bugs older than #86, fixed in part 4 (Dave): expected failures answer cleanly, not with a 500."""

	def test_the_login_page_only_redirects_within_the_site(self):
		post = lambda nxt: self.client.post(reverse('auth_login'), {'username': 'in_a', 'password': 'pw', 'next': nxt})
		self.assertEqual(post('/candidates/')['Location'], '/candidates/')
		self.assertEqual(post('https://evil.example.org/')['Location'], '/dashboard/')  # not an open redirect
		self.assertEqual(post('//evil.example.org/')['Location'], '/dashboard/')

	def test_a_search_with_no_terms_has_no_results(self):
		self.client.force_login(self.user_a)
		for url in (reverse('search'), reverse('search') + '?q=', reverse('search') + '?q=%20'):
			self.assertEqual(self.client.get(url).status_code, 200, url)

	def test_rising_transients_take_the_number_of_days_from_the_url(self):
		self.client.force_login(self.user_a)
		self.assertEqual(self.client.get(reverse('get_rising_transients', args=['5'])).status_code, 200)

	def test_an_unknown_query_is_a_404(self):
		self.client.force_login(self.user_a)
		self.assertEqual(self.client.get(reverse('query_api', args=['no_such_query'])).status_code, 404)
		self.assertEqual(self.client.get(reverse('download_bulk_photometry', args=['no_such_query'])).status_code, 404)

	def test_users_can_still_change_their_password_and_nothing_else_of_djangos_auth_is_routed(self):
		self.client.force_login(self.user_a)
		self.assertEqual(self.client.get(reverse('password_change')).status_code, 200)
		changed = self.client.post(reverse('password_change'), {
			'old_password': 'pw', 'new_password1': 'a-Longer-pass-86', 'new_password2': 'a-Longer-pass-86'})
		self.assertEqual(changed['Location'], reverse('password_change_done'))
		for name in ('password_reset', 'login'):
			with self.assertRaises(NoReverseMatch):
				reverse(name)

# Tests for #95 part 1: the shared usable-points rules, usable redshifts and the (1+z) term in
# absolute magnitudes, and the light-curve plots on Roman-shaped data (negative forced-photometry
# fluxes, a sentinel redshift of -99 (#71), fluxes with no magnitudes).
import datetime
import math

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from .common.utilities import absolute_mag_offset, is_usable_redshift, usable_redshift
from .data import PhotometryService
from .data.PhotometryService import ZP_DERIVED, ZP_INFERRED
from .models import (Host, Instrument, Observatory, ObservationGroup, PhotometricBand, Telescope, Transient,
                     TransientPhotData, TransientPhotometry, TransientStatus)
from .templatetags.transient_detail_extras import DL, distmod


class RomanFixture:
	"""One Roman transient with a WFI photometry set; `point()` adds a TransientPhotData."""

	@classmethod
	def setUpTestData(cls):
		cls.user = User.objects.create_user('usable_points_tester', password='pw')
		cls.audit = dict(created_by=cls.user, modified_by=cls.user)
		cls.status = TransientStatus.objects.create(name='New', **cls.audit)
		cls.group = ObservationGroup.objects.create(name='Roman', **cls.audit)
		observatory = Observatory.objects.create(name='Roman', utc_offset=0, tz_name='UTC', **cls.audit)
		telescope = Telescope.objects.create(name='Roman', observatory=observatory, latitude=0.0, longitude=0.0,
		                                     elevation=0.0, **cls.audit)
		cls.wfi = Instrument.objects.create(name='WFI', telescope=telescope, **cls.audit)
		cls.bands = {name: PhotometricBand.objects.create(name=name, instrument=cls.wfi, **cls.audit)
		             for name in ('F062', 'F106', 'F158')}
		cls.transient = cls.make_transient('AT2026test', redshift=-99.0)
		cls.photometry = cls.make_photometry(cls.transient)

	@classmethod
	def make_transient(cls, name, redshift=None):
		return Transient.objects.create(name=name, ra=10.0, dec=-20.0, status=cls.status, obs_group=cls.group,
		                                redshift=redshift, **cls.audit)

	@classmethod
	def make_photometry(cls, transient):
		return TransientPhotometry.objects.create(transient=transient, instrument=cls.wfi, obs_group=cls.group,
		                                          **cls.audit)

	def point(self, band='F062', day=0, flux=None, flux_err=None, zp=None, mag=None, mag_err=None,
	          photometry=None):
		return TransientPhotData.objects.create(
			photometry=photometry or self.photometry, band=self.bands[band],
			obs_date=timezone.make_aware(datetime.datetime(2026, 10, 1)) + datetime.timedelta(days=day),
			flux=flux, flux_err=flux_err, flux_zero_point=zp, mag=mag, mag_err=mag_err, **self.audit)

	def sort(self):
		return PhotometryService.usable_points(TransientPhotData.objects.filter(photometry__transient=self.transient))


class UsablePointsTests(RomanFixture, TestCase):

	def test_a_stored_zero_point_is_used_and_negative_fluxes_are_kept(self):
		p = self.point(flux=-59.1, flux_err=75.1, zp=31.4)
		usable, dropped = self.sort()
		self.assertEqual(usable[p.id], {'mag_ok': False, 'flux_ok': True, 'zp': 31.4, 'zp_flag': None})
		self.assertEqual(dropped, [])

	def test_a_missing_zero_point_is_derived_from_a_positive_flux_and_its_magnitude(self):
		p = self.point(flux=237.9, flux_err=16.3, mag=25.459)
		usable, _ = self.sort()
		self.assertTrue(usable[p.id]['flux_ok'])
		self.assertEqual(usable[p.id]['zp_flag'], ZP_DERIVED)
		self.assertAlmostEqual(usable[p.id]['zp'], 25.459 + 2.5*math.log10(237.9))

	def test_a_missing_zero_point_is_inferred_from_its_photometry_set_and_band(self):
		self.point(day=0, flux=171.0, flux_err=40.3, zp=31.4)
		self.point(day=5, flux=397.5, flux_err=42.5, zp=31.4)
		p = self.point(day=10, flux=-11.6, flux_err=65.8)  # negative, no magnitude: nothing to derive from
		usable, _ = self.sort()
		self.assertEqual((usable[p.id]['zp'], usable[p.id]['zp_flag']), (31.4, ZP_INFERRED))

	def test_inferring_needs_exactly_one_zero_point_in_the_set_and_band(self):
		self.point(day=0, flux=171.0, flux_err=40.3, zp=31.4)
		self.point(day=5, flux=397.5, flux_err=42.5, zp=31.0)
		p = self.point(day=10, flux=-11.6, flux_err=65.8)
		usable, dropped = self.sort()
		self.assertNotIn(p.id, usable)
		self.assertIn((p.id, 'no zero point; fix the data'), dropped)

	def test_inferring_stays_within_its_photometry_set_and_band(self):
		other = self.make_photometry(self.transient)
		self.point(band='F062', flux=171.0, flux_err=40.3, zp=31.4, photometry=other)
		self.point(band='F106', flux=171.0, flux_err=40.3, zp=31.4)
		p = self.point(band='F062', flux=-11.6, flux_err=65.8)
		usable, dropped = self.sort()
		self.assertIn((p.id, 'no zero point; fix the data'), dropped)

	def test_an_unusable_flux_keeps_a_point_with_a_magnitude(self):
		p = self.point(flux=100.0, flux_err=None, mag=24.0, mag_err=0.1)
		usable, _ = self.sort()
		self.assertEqual((usable[p.id]['mag_ok'], usable[p.id]['flux_ok']), (True, False))

	def test_a_magnitude_alone_is_usable(self):
		p = self.point(mag=22.0, mag_err=0.05)
		usable, _ = self.sort()
		self.assertEqual(usable[p.id], {'mag_ok': True, 'flux_ok': False, 'zp': None, 'zp_flag': None})

	def test_points_nothing_can_use_are_dropped_with_a_reason(self):
		no_error = self.point(day=0, flux=100.0, zp=31.4)
		zero_error = self.point(day=1, flux=100.0, flux_err=0.0, zp=31.4)
		nothing = self.point(day=2)
		usable, dropped = self.sort()
		self.assertEqual(usable, {})
		self.assertCountEqual(dropped, [(no_error.id, 'flux without an error'),
		                                (zero_error.id, 'flux error is not above 0'),
		                                (nothing.id, 'no flux or magnitude')])


class RedshiftTests(SimpleTestCase):

	def test_only_finite_redshifts_above_zero_are_usable(self):
		for z in (None, -99.0, 0.0, float('nan'), float('inf')):
			self.assertFalse(is_usable_redshift(z), z)
		self.assertTrue(is_usable_redshift(0.5))

	def test_the_transient_redshift_comes_first_then_the_host_spec_z_then_its_photo_z(self):
		host = Host(redshift=0.2, photo_z=0.3)
		self.assertEqual(usable_redshift(Transient(redshift=0.1, host=host)), 0.1)
		self.assertEqual(usable_redshift(Transient(redshift=-99.0, host=host)), 0.2)
		self.assertEqual(usable_redshift(Transient(redshift=None, host=Host(photo_z=0.3))), 0.3)
		self.assertIsNone(usable_redshift(Transient(redshift=-99.0)))

	def test_the_absolute_magnitude_offset_includes_the_bandwidth_term(self):
		# Dave's check (2026-12-16): at z = 3, mu = 47.03 and 2.5 log10(1+z) = 1.51, so m - M = 45.52
		self.assertAlmostEqual(absolute_mag_offset(3.0), 45.52, places=2)
		self.assertAlmostEqual(absolute_mag_offset(0.0085), 32.82 - 2.5*math.log10(1.0085), places=2)

	def test_the_detail_page_filters_show_a_dash_for_an_unusable_redshift(self):
		self.assertEqual(distmod(-99.0), '—')
		self.assertEqual(DL(None), '—')
		self.assertEqual(distmod(0.0085), '32.820')  # Dave's check: 32.82


class LightCurvePlotTests(RomanFixture, TestCase):
	"""The detail, summary and flux plots answer with a plot or an empty response, never a 500."""

	PLOTS = ('lightcurveplot_detail', 'lightcurveplot_summary', 'lightcurveplot_flux')

	def setUp(self):
		self.client.force_login(self.user)

	def get(self, name, transient):
		response = self.client.get(reverse(name, args=[transient.id]))
		self.assertEqual(response.status_code, 200, name)
		return response.content.decode()

	def add_roman_light_curve(self):
		"""Detections with magnitudes, plus negative and faint forced-photometry fluxes (upper limits)."""
		for day, flux, err, mag in ((0, 171.0, 40.3, 25.82), (5, 397.5, 42.5, 24.90), (10, 237.9, 16.3, 25.46),
		                            (15, -11.6, 65.8, None), (20, -279.8, 96.9, None), (25, 40.0, 30.0, None)):
			self.point(day=day, flux=flux, flux_err=err, zp=31.4, mag=mag, mag_err=0.1 if mag else None)

	def test_a_sentinel_redshift_plots_without_an_absolute_magnitude_axis(self):
		self.add_roman_light_curve()
		for name in self.PLOTS:
			body = self.get(name, self.transient)
			self.assertTrue(body, name)
		self.assertNotIn('Abs. Mag', self.get('lightcurveplot_detail', self.transient))

	def test_a_usable_redshift_gets_the_absolute_magnitude_axis(self):
		self.transient.redshift = 1.0
		self.transient.save()
		self.add_roman_light_curve()
		self.assertIn('Abs. Mag', self.get('lightcurveplot_detail', self.transient))

	def test_fluxes_without_magnitudes_do_not_break_the_plots(self):
		# high S/N fluxes with no magnitude: nothing on the magnitude plots, so an empty response
		for day in (0, 5):
			self.point(day=day, flux=0.05, flux_err=0.002, zp=23.9)
		for name in self.PLOTS:
			self.get(name, self.transient)

	def test_a_point_with_no_zero_point_and_nothing_to_infer_from_is_left_out(self):
		self.add_roman_light_curve()
		self.point(band='F158', day=30, flux=-50.0, flux_err=40.0)  # alone in its band: dropped
		for name in self.PLOTS:
			self.get(name, self.transient)

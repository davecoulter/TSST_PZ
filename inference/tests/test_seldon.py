"""The SELDON plug-in: the conversion from STZ's document (no model needed), and one real run with the
weights in the image. Run inside the image: docker run --rm stz_inference:dev python -m pytest -q tests
"""
import math

import pytest

from plugins.base import FAILED, SUCCESSFUL
from plugins.seldon import SeldonPlugin


def document(points):
    columns = ('id', 'mjd', 'band', 'instrument', 'flux', 'flux_err', 'zp', 'zp_flag')
    return {'schema_version': 1, 'input_kind': 'transient_lightcurve',
            'transient': {'id': 1, 'name': 'AT2026test', 'ra': 0.0, 'dec': 0.0, 'redshift': None},
            'points': {c: [p[i] for p in points] for i, c in enumerate(columns)}, 'dropped': []}


ROMAN = [  # id, mjd, band, instrument, flux (nJy), flux_err, zp, zp_flag
    (1, 61316.41, 'F062', 'WFI', 171.0, 40.3, 31.4, None),
    (2, 61316.42, 'F106', 'WFI', 218.5, 47.6, 31.4, None),
    (3, 61321.16, 'F062', 'WFI', 397.5, 42.5, 31.4, None),
    (4, 61321.17, 'F158', 'WFI', 152.0, 45.9, 31.4, None),
    (5, 61326.20, 'F062', 'WFI', 237.9, 16.3, 31.4, None),
    (6, 61326.21, 'F213', 'WFI', -279.8, 96.9, 31.4, None),
]


NIRCAM = [  # Eos-like: JWST NIRCam only, zero point 28.9
    (11, 61200.10, 'F277W', 'NIRCam', 40.0, 4.0, 28.9, None),
    (12, 61200.11, 'F356W', 'NIRCam', 55.0, 5.0, 28.9, None),
    (13, 61210.10, 'F277W', 'NIRCam', 80.0, 4.0, 28.9, None),
    (14, 61210.11, 'F444W', 'NIRCam', 70.0, 6.0, 28.9, None),
    (15, 61220.10, 'F300M', 'NIRCam', 60.0, 5.0, 28.9, None),
    (16, 61220.11, 'F410M', 'NIRCam', 50.0, 6.0, 28.9, None),
]


@pytest.fixture(scope='module')
def seldon():
    plugin = SeldonPlugin()  # the image's SELDON_EXTRA_BANDS: the NIRCam filters
    plugin.load()
    return plugin


@pytest.fixture(scope='module')
def seldon_own_bands():
    plugin = SeldonPlugin(extra_bands=[])
    plugin.load()
    return plugin


def test_conversion_rescales_to_zero_point_27_5_and_skips_unknown_bands():
    plugin = SeldonPlugin()
    plugin.bandpass = {'f062': 6, 'f106': 8}  # a stand-in for the model's band list
    rows, skipped = plugin.convert(document([
        (1, 61316.4, 'F062', 'WFI', 171.0, 40.3, 31.4, None),
        (2, 61316.3, 'F106', 'WFI', 10.0, 1.0, 23.9, None),
        (3, 61316.5, 'F444W', 'NIRCam', 5.0, 1.0, 23.9, None)])['points'])
    assert skipped == ['F444W']
    (mjd_a, flux_a, err_a, band_a, name_a), (mjd_b, flux_b, _, band_b, name_b) = rows  # sorted by time
    assert (name_a, band_a, name_b, band_b) == ('F106', 8, 'F062', 6)
    assert math.isclose(flux_a, 10.0 * 10 ** (-0.4 * (23.9 - 27.5)))
    assert math.isclose(flux_b, 171.0 * 10 ** (-0.4 * (31.4 - 27.5)))


def test_a_real_run_returns_classes_redshift_forecast_and_embedding(seldon):
    [outcome] = seldon.run([document(ROMAN)])
    assert outcome.status == SUCCESSFUL, outcome.message
    result = outcome.result
    assert len(result['class_probs']) == 12 and math.isclose(sum(result['class_probs'].values()), 1, abs_tol=1e-3)
    assert 'SNIa' in result['class_probs']
    assert isinstance(result['redshift'], float)
    assert result['forecast']['zp'] == 27.5
    assert sorted(result['forecast']['bands']) == ['F062', 'F106', 'F158', 'F213']
    f062 = result['forecast']['bands']['F062']
    assert len(f062['mjd']) == len(f062['flux']) == len(f062['flux_err']) == 100
    assert f062['mjd'][0] < 61316.41 and f062['mjd'][-1] > 61326.20  # padded around the data, in MJD
    assert len(result['embedding']) == 6
    assert result['warnings'] == [] and result['untrained_bands'] == []
    assert outcome.extra == {'points_in': 6, 'points_used': 6, 'skipped_bands': []}


def test_few_points_still_run_with_a_warning_and_no_known_bands_fail(seldon):
    [few, none] = seldon.run([document(ROMAN[:2]),
                              document([(9, 61316.4, 'F999X', 'Imaginary', 5.0, 1.0, 23.9, None)])])
    assert few.status == SUCCESSFUL and 'Too few points' in few.result['warnings'][0]
    assert none.status == FAILED and 'F999X' in none.message


def test_added_bands_are_sampled_exactly_like_the_models_own(seldon):
    import torch
    stored = seldon.experiment.model.embedder.band_embedding.emb.weight
    # The checkpoint keeps the curves the model was trained with. Roman and ZTF still match sncosmo's today;
    # LSST's have since been revised in sncosmo, so they're no test of the sampling.
    for name in ('f062', 'f213', 'ztfg', 'ztfr'):
        curve, _ = seldon.sample_curve(name)
        assert torch.allclose(curve[0], stored[seldon.bandpass[name]], atol=1e-5), name
    assert seldon.bandpass['f444w'] >= seldon.trained_bands == 28
    assert 'f070w,f090w' in seldon.version()['extra_bands']


def test_nircam_runs_with_a_warning_and_lists_the_untrained_bands(seldon):
    [outcome] = seldon.run([document(NIRCAM)])
    assert outcome.status == SUCCESSFUL, outcome.message
    assert outcome.result['untrained_bands'] == ['F277W', 'F300M', 'F356W', 'F410M', 'F444W']
    assert 'not trained on (F277W, F300M, F356W, F410M, F444W)' in outcome.result['warnings'][0]
    assert sorted(outcome.result['forecast']['bands']) == ['F277W', 'F300M', 'F356W', 'F410M', 'F444W']


def test_adding_bands_leaves_results_in_the_models_own_bands_unchanged(seldon, seldon_own_bands):
    [with_extra] = seldon.run([document(ROMAN)])
    [without] = seldon_own_bands.run([document(ROMAN)])
    assert with_extra.result == without.result
    [refused] = seldon_own_bands.run([document(NIRCAM)])
    assert refused.status == FAILED


def test_the_same_input_gives_the_same_result(seldon):
    first, second = seldon.run([document(ROMAN), document(ROMAN)])
    assert first.result == second.result

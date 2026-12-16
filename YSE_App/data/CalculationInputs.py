"""Input documents for value-added calculations (#95).

STZ builds each run's input, as the user who asked for the run, and hands it to a worker; workers never
touch the database. An input kind is a function (user, transient) -> document. Each calculation names its
kind in CalculationService.CALCULATION_INPUT_KIND, so a new calculation on the same kind of data needs no
new code here; a new kind of data (host photometry, spectra) adds a function to INPUT_KINDS.

Documents are in STZ's own units. Converting to a model's format (SELDON's zero point 27.5, band indices)
is the worker plug-in's job, so a model change never needs an STZ deploy.
"""
import hashlib
import json

from YSE_App.common.utilities import date_to_mjd, usable_redshift
from YSE_App.data import PhotometryService

SCHEMA_VERSION = 1
POINT_COLUMNS = ('id', 'mjd', 'band', 'instrument', 'flux', 'flux_err', 'zp', 'zp_flag')


def transient_lightcurve(user, transient):
    """The transient's photometry that `user` can see, as fluxes with zero points.

    Points carrying any data-quality flag (bad data, superseded re-posts) are left out. Of the rest, a
    point goes in if its flux is usable by PhotometryService.usable_points; the others are listed in
    `dropped` with the reason. Points are sorted by time, then id."""
    photdata = PhotometryService.GetAuthorizedTransientPhotData_ByUser_ByTransient(
        user, transient.id, includeBadData=False)
    usable, dropped = PhotometryService.usable_points(photdata)
    flux_ids = [i for i, u in usable.items() if u['flux_ok']]
    dropped = dropped + [(i, 'magnitude only (no flux)') for i, u in usable.items() if not u['flux_ok']]

    rows = sorted(photdata.filter(id__in=flux_ids).values(
        'id', 'obs_date', 'flux', 'flux_err', 'band__name', 'band__instrument__name'),
        key=lambda r: (r['obs_date'], r['id']))
    mjds = [float(m) for m in date_to_mjd([r['obs_date'] for r in rows])] if rows else []

    points = {column: [] for column in POINT_COLUMNS}
    for row, mjd in zip(rows, mjds):
        point = usable[row['id']]
        for column, value in (('id', row['id']), ('mjd', mjd), ('band', row['band__name']),
                              ('instrument', row['band__instrument__name']), ('flux', row['flux']),
                              ('flux_err', row['flux_err']), ('zp', point['zp']), ('zp_flag', point['zp_flag'])):
            points[column].append(value)

    return {
        'schema_version': SCHEMA_VERSION,
        'input_kind': 'transient_lightcurve',
        'transient': {'id': transient.id, 'name': transient.name, 'ra': transient.ra, 'dec': transient.dec,
                      'redshift': usable_redshift(transient)},
        'points': points,
        'dropped': [{'id': i, 'reason': reason} for i, reason in sorted(dropped)],
    }


INPUT_KINDS = {
    'transient_lightcurve': transient_lightcurve,
}


def fingerprint(document):
    """SHA-256 of what a calculation computes from: the schema, the kind and the points (not who asked,
    not the dropped list). The same data gives the same fingerprint for any user."""
    canonical = json.dumps({key: document[key] for key in ('schema_version', 'input_kind', 'points')},
                           sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(canonical.encode()).hexdigest()


def visible_point_ids(user, transient):
    """Ids of every point of the transient that `user` can see, flagged or not: the access check for
    showing a run built from other points."""
    return set(PhotometryService.GetAuthorizedTransientPhotData_ByUser_ByTransient(
        user, transient.id, includeBadData=True).values_list('id', flat=True))

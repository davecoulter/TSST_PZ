import math

from YSE_App.models import *
from django.db.models import Q
from YSE_App.models import phot_models

# Flags on a usable point whose flux zero point wasn't stored (#95)
ZP_DERIVED = 'zp_derived'    # from its own magnitude: zp = mag + 2.5 log10(flux)
ZP_INFERRED = 'zp_inferred'  # the one zero point the rest of its photometry set and band share


def _finite(value):
    return value is not None and math.isfinite(value)


def usable_points(photdata):
    """Sort photometry points into usable and dropped: the one place these rules live (#95), used by
    the light-curve plots and the inputs to calculations such as SELDON.

    `photdata` is a TransientPhotData queryset. Returns (usable, dropped):
      usable:  {id: {'mag_ok': bool, 'flux_ok': bool, 'zp': float or None, 'zp_flag': None,
                     ZP_DERIVED or ZP_INFERRED}}
      dropped: [(id, reason)]

    A point is usable if its magnitude or its flux is. A magnitude is usable if it's a finite number.
    A flux is usable with a finite flux, a flux error above 0, and a zero point: the point's own; else,
    for a positive flux with a magnitude, derived from that magnitude; else the single zero point that
    the other points of its photometry set and band share; otherwise the flux isn't usable ("no zero
    point; fix the data"). Negative fluxes are kept: forced photometry measures them.
    """
    rows = list(photdata.values('id', 'flux', 'flux_err', 'flux_zero_point', 'mag', 'photometry_id', 'band_id'))

    # Zero points stored per photometry set and band, for points that have none
    stored_zps = {}
    for row in rows:
        if _finite(row['flux_zero_point']):
            stored_zps.setdefault((row['photometry_id'], row['band_id']), set()).add(row['flux_zero_point'])

    usable, dropped = {}, []
    for row in rows:
        flux, flux_err, mag = row['flux'], row['flux_err'], row['mag']
        mag_ok = _finite(mag)
        zp, zp_flag, flux_reason = None, None, None

        if not _finite(flux):
            flux_reason = 'no flux or magnitude'
        elif not _finite(flux_err):
            flux_reason = 'flux without an error'
        elif flux_err <= 0:
            flux_reason = 'flux error is not above 0'
        elif _finite(row['flux_zero_point']):
            zp = row['flux_zero_point']
        elif flux > 0 and mag_ok:
            zp, zp_flag = mag + 2.5*math.log10(flux), ZP_DERIVED
        else:
            shared = stored_zps.get((row['photometry_id'], row['band_id']), set())
            if len(shared) == 1:
                zp, zp_flag = next(iter(shared)), ZP_INFERRED
            else:
                flux_reason = 'no zero point; fix the data'
        flux_ok = flux_reason is None

        if mag_ok or flux_ok:
            usable[row['id']] = {'mag_ok': mag_ok, 'flux_ok': flux_ok, 'zp': zp, 'zp_flag': zp_flag}
        else:
            dropped.append((row['id'], flux_reason))
    return usable, dropped

def GetUserGroupQuery(user):
    user_groups = []
    for g in user.groups.all():
        user_groups.append(g.name)

    no_group = Q(groups__isnull=True)
    contains_group = Q(groups__name__in=user_groups)

    return no_group, contains_group

def GetAuthorizedTransientPhotometry_ByUser(user):
    group_query_tuple = GetUserGroupQuery(user)
    allowed_phot = TransientPhotometry.objects.filter(group_query_tuple[0] | group_query_tuple[1]).distinct()

    return allowed_phot

def GetAuthorizedTransientPhotometry_ByUser_ByTransient(user, transient_id):

    allowed_phot_by_group = GetAuthorizedTransientPhotometry_ByUser(user)
    transient_query = Q(transient=transient_id)
    allowed_phot_by_group_by_transient = allowed_phot_by_group.filter(transient_query).distinct()

    return allowed_phot_by_group_by_transient

def GetAuthorizedHostPhotometry_ByUser(user):
    host_query_tuple = GetUserGroupQuery(user)
    allowed_phot = HostPhotometry.objects.filter(host_query_tuple[0] | host_query_tuple[1]).distinct()

    return allowed_phot

def GetAuthorizedHostPhotometry_ByUser_ByHost(user, host_id):
    allowed_phot_by_group = GetAuthorizedHostPhotometry_ByUser(user)
    host_query = Q(host=host_id)
    allowed_phot_by_group_by_host = allowed_phot_by_group.filter(host_query).distinct()

    return allowed_phot_by_group_by_host

def GetAuthorizedTransientPhotData_ByUser(user, includeBadData=True):
    allowed_phot = GetAuthorizedTransientPhotometry_ByUser(user)
    phot_ids = allowed_phot.values('id')
    allowed_phot_data_query = Q(photometry__id__in=phot_ids)
    allowed_phot_data = _GetTransientPhotData(includeBadData, allowed_phot_data_query)

    return allowed_phot_data

def GetAuthorizedTransientPhotData_ByUser_ByTransient(user, transient_id, includeBadData=True):
    allowed_phot = GetAuthorizedTransientPhotometry_ByUser_ByTransient(user, transient_id)
    phot_ids = allowed_phot.values('id')
    allowed_phot_data_query = Q(photometry__id__in=phot_ids)
    allowed_phot_data = _GetTransientPhotData(includeBadData, allowed_phot_data_query)

    return allowed_phot_data

def GetAuthorizedHostPhotData_ByUser(user, includeBadData=True):
    allowed_phot = GetAuthorizedHostPhotometry_ByUser(user)
    phot_ids = allowed_phot.values('id')
    allowed_phot_data_query = Q(photometry__id__in=phot_ids)
    allowed_phot_data = _GetHostPhotData(includeBadData, allowed_phot_data_query)

    return allowed_phot_data

def GetAuthorizedHostPhotData_ByUser_ByHost(user, host_id, includeBadData=True):
    allowed_phot = GetAuthorizedHostPhotometry_ByUser_ByHost(user, host_id)
    phot_ids = allowed_phot.values('id')
    allowed_phot_data_query = Q(photometry__id__in=phot_ids)
    allowed_phot_data = _GetHostPhotData(includeBadData, allowed_phot_data_query)

    return allowed_phot_data

def GetAuthorizedTransientPhotData_ByPhotometry(user, photometry_id, includeBadData=True):
    # First check if they're allowed to access...
    allowed_phot = GetAuthorizedTransientPhotometry_ByUser(user).filter(pk=photometry_id)

    phot_data = None
    if allowed_phot:
        #... then get the data according to the dq flag preference
        query = Q(photometry__id=photometry_id)
        phot_data = _GetTransientPhotData(includeBadData, query)

    return phot_data

def GetAuthorizedHostPhotData_ByPhotometry(user, photometry_id, includeBadData=True):
    # First check if they're allowed to access...
    allowed_phot = GetAuthorizedHostPhotometry_ByUser(user).filter(photometry__id=photometry_id)

    phot_data = None
    if allowed_phot:
        # ... then get the data according to the dq flag preference
        query = Q(pk=photometry_id)
        phot_data = _GetHostPhotData(includeBadData, query)

    return phot_data


# This are private methods. Don't invoke them outside of this module!
def _GetTransientPhotData(includeBadData,filter):
    if includeBadData:
        return TransientPhotData.objects.filter(filter)
    else:
        return TransientPhotData.objects.exclude(data_quality__isnull=False).filter(filter)

def _GetHostPhotData(includeBadData, filter):
    if includeBadData:
        return HostPhotData.objects.filter(filter)
    else:
        return HostPhotData.objects.exclude(data_quality__isnull=False).filter(filter)

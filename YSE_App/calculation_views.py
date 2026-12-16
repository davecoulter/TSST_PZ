# The Modeling tab on the transient page (#95): start a value-added calculation (SELDON first), poll while
# it runs, and show the result. Plain login_required views like the light-curve plots: runs are not in the
# public API on purpose (see the plan's "API parity").
#
# The tab shows each calculation in DISPLAYS. What a viewer sees comes from CalculationService.viewer_runs,
# built from their own photometry, so a run that used a point they can't see is never shown.
import json
import math

import numpy as np
from bokeh.embed import components
from bokeh.models import ColumnDataSource, HoverTool, Legend, LegendItem
from bokeh.plotting import figure
from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_GET, require_POST

from .data import CalculationService
from .models import CalculationRun, PhotometricBand, Transient
from .view_utils import band_colors

SELDON = CalculationRun.Calculation.SELDON
SELDON_ZP = 27.5
STALE_LINES = {
    'new_data': 'New data since this run: re-run to include it.',
    'newer_model': 'A newer model is available: re-run to use it.',
}


def _calculation(calculation):
    if calculation not in CalculationRun.Calculation.values:
        raise Http404('Unknown calculation')
    return calculation


@login_required
@require_POST
def calculation_start(request, transient_id, calculation):
    """Start (or reuse) a run for the viewer's own data. JSON: status, how (created/active/cached)."""
    transient = get_object_or_404(Transient, pk=transient_id)
    try:
        run, how = CalculationService.start(request.user, transient, _calculation(calculation))
    except CalculationService.NoUsableData as e:
        return JsonResponse({'error': str(e)}, status=400)
    return JsonResponse({'run_id': str(run.run_id), 'status': run.status, 'how': how})


@login_required
@require_GET
def calculation_status(request, transient_id, calculation):
    """Polled while a run is active. JSON: active (bool) and its status."""
    transient = get_object_or_404(Transient, pk=transient_id)
    document, fp = CalculationService.build_input(request.user, transient, _calculation(calculation))
    active = CalculationRun.objects.filter(
        transient=transient, calculation=calculation, input_fingerprint=fp,
        status__in=CalculationRun.ACTIVE).order_by('created_date', 'id').first()
    return JsonResponse({'active': bool(active), 'status': active.status if active else None})


@login_required
@require_GET
def modeling_fragment(request, transient_id):
    """The Modeling tab's content: one section per calculation."""
    transient = get_object_or_404(Transient, pk=transient_id)
    sections = []
    for calculation, display in DISPLAYS.items():
        viewer = CalculationService.viewer_runs(request.user, transient, calculation)
        sections.append(dict(display(viewer), **_common(viewer, calculation)))
    return render(request, 'YSE_App/modeling_fragment.html', {'transient': transient, 'sections': sections})


def _common(viewer, calculation):
    """What every calculation's section shows: the run, its touts and the button's state."""
    run = viewer.run
    return {
        'calculation': calculation,
        'label': CalculationRun.Calculation(calculation).label,
        'run': run,
        'version': _version(run, calculation) if run else None,
        'stale': [STALE_LINES[s] for s in viewer.stale],
        'active': viewer.active,
        'failed': viewer.failed,
        'usable_points': len(viewer.document['points']['id']),
        'dropped_points': len(viewer.document['dropped']),
    }


def _version(run, calculation):
    """The run's model, from the version the worker reported: {'image': ..., 'plugin': {...}}."""
    try:
        version = json.loads(run.version)
    except ValueError:
        return {'image': '', 'plugin': {}}
    return {'image': version.get('image', ''), 'plugin': version.get('plugins', {}).get(calculation, {})}


# --- SELDON ----------------------------------------------------------------------------------------

def seldon_display(viewer):
    """The forecast over the viewer's photometry, the class radar, the top classes and the redshift."""
    result = viewer.run.result if viewer.run else None
    if not result:
        return {'script': '', 'plots': []}
    probs = result.get('class_probs', {})
    forecast, radar = seldon_forecast(viewer.document, result), seldon_radar(probs)
    script, divs = components((forecast, radar))
    return {
        'script': script, 'plots': divs,
        'top_classes': sorted(probs.items(), key=lambda kv: -kv[1])[:3],
        'redshift': result.get('redshift'),
        'warnings': result.get('warnings', []),
        'points_used': result.get('points_used'),
    }


def seldon_forecast(document, result):
    """Per band: the viewer's points at zero point 27.5 (squares where the zero point was derived or
    inferred) and SELDON's curve with a shaded ±1σ band. Colours as in the light-curve plots."""
    points = document['points']
    curves = result.get('forecast', {}).get('bands', {})
    names = sorted(set(points['band']) | set(curves))
    pairs = set(zip(points['band'], points['instrument']))
    bands = PhotometricBand.objects.filter(
        name__in=names, instrument__name__in={i for _, i in pairs}).select_related('instrument').order_by('id')
    colors = {b.name: c for b, c in band_colors([b for b in bands if (b.name, b.instrument.name) in pairs]).items()}

    ax = figure(plot_width=600, plot_height=380, sizing_mode='scale_width', tools='pan,wheel_zoom,box_zoom,reset,save')
    ax.xaxis.axis_label = 'MJD'
    ax.yaxis.axis_label = 'Flux (zero point %g)' % SELDON_ZP
    items, point_glyphs = [], []
    for name in names:
        color = colors.get(name, '#777777')
        renderers = []
        curve = curves.get(name)
        if curve:
            flux, err = np.array(curve['flux']), np.array(curve['flux_err'])
            renderers.append(ax.varea(x=curve['mjd'], y1=flux - err, y2=flux + err, fill_color=color, fill_alpha=0.2))
            renderers.append(ax.line(curve['mjd'], flux, line_color=color, line_width=2))
        rows = [i for i, b in enumerate(points['band']) if b == name]
        if rows:
            scale = [10 ** (-0.4 * (points['zp'][i] - SELDON_ZP)) for i in rows]
            flux = [points['flux'][i] * s for i, s in zip(rows, scale)]
            err = [points['flux_err'][i] * s for i, s in zip(rows, scale)]
            mjd = [points['mjd'][i] for i in rows]
            flagged = [bool(points['zp_flag'][i]) for i in rows]
            renderers.append(ax.segment(mjd, [f - e for f, e in zip(flux, err)], mjd, [f + e for f, e in zip(flux, err)],
                                        line_color=color))
            for marker, keep in (('circle', False), ('square', True)):
                sel = [k for k, f in enumerate(flagged) if f == keep]
                if not sel:
                    continue
                source = ColumnDataSource({'mjd': [mjd[k] for k in sel], 'flux': [flux[k] for k in sel],
                                           'err': [err[k] for k in sel], 'band': [name] * len(sel)})
                glyph = getattr(ax, marker)('mjd', 'flux', source=source, size=7, fill_color=color, line_color='#333333')
                renderers.append(glyph)
                point_glyphs.append(glyph)
        items.append(LegendItem(label=name, renderers=renderers))
    # one hover tool for all the points, so the toolbar has one icon
    ax.add_tools(HoverTool(renderers=point_glyphs, tooltips=[
        ('band', '@band'), ('MJD', '@mjd{0.00}'), ('flux', '@flux{0.00} ± @err{0.00}')]))
    ax.add_layout(Legend(items=items, click_policy='hide'), 'right')
    ax.toolbar.logo = None
    return ax


def seldon_radar(probs):
    """Class probabilities as a filled polygon on hidden axes (Bokeh 2.4 has no polar axes): vertex i is at
    angle θ_i, distance p_i, with rings at 0.2-1.0. Classes in alphabetical order, from the top, clockwise.
    The idea is from Justin's notebook."""
    names = sorted(probs)
    ax = figure(plot_width=380, plot_height=380, sizing_mode='scale_width', match_aspect=True,
                x_range=(-1.45, 1.45), y_range=(-1.3, 1.3), tools='save')
    ax.axis.visible = False
    ax.grid.visible = False
    ax.outline_line_color = None
    ax.toolbar.logo = None
    if not names:
        return ax
    angles = [math.pi / 2 - 2 * math.pi * i / len(names) for i in range(len(names))]
    circle = np.linspace(0, 2 * math.pi, 120)
    for r in (0.2, 0.4, 0.6, 0.8, 1.0):
        ax.line(r * np.cos(circle), r * np.sin(circle), line_color='#cccccc', line_width=1)
    ax.text([0.02] * 5, [0.2, 0.4, 0.6, 0.8, 1.0], text=['0.2', '0.4', '0.6', '0.8', '1.0'],
            text_font_size='7pt', text_color='#999999', text_baseline='bottom')
    ax.segment([0] * len(names), [0] * len(names), [math.cos(a) for a in angles], [math.sin(a) for a in angles],
               line_color='#cccccc')
    xs = [probs[n] * math.cos(a) for n, a in zip(names, angles)]
    ys = [probs[n] * math.sin(a) for n, a in zip(names, angles)]
    ax.patch(xs, ys, fill_color='#3c8dbc', fill_alpha=0.35, line_color='#3c8dbc', line_width=2)
    source = ColumnDataSource({'x': xs, 'y': ys, 'name': names, 'p': [probs[n] for n in names]})
    dots = ax.circle('x', 'y', source=source, size=5, color='#3c8dbc')
    ax.add_tools(HoverTool(renderers=[dots], tooltips=[('class', '@name'), ('probability', '@p{0.000}')]))
    labels = {}  # alignment -> [(name, angle)], so labels sit outside the ring on either side
    for name, a in zip(names, angles):
        align = 'center' if abs(math.cos(a)) < 0.2 else 'left' if math.cos(a) > 0 else 'right'
        labels.setdefault(align, []).append((name, a))
    for align, group in labels.items():
        ax.text([1.1 * math.cos(a) for _, a in group], [1.1 * math.sin(a) for _, a in group],
                text=[n for n, _ in group], text_align=align, text_baseline='middle', text_font_size='9pt')
    return ax


# calculation -> display(viewer) -> template context for its section
DISPLAYS = {
    SELDON: seldon_display,
}

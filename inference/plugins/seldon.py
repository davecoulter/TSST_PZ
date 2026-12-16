"""SELDON (https://github.com/skai-institute/seldon), a neural-ODE light-curve model: class probabilities,
a redshift estimate, a model light curve per band with uncertainty, and a 6-number embedding (#95).

Based on Jack O'Brien's notebook (collab_scratch/SELDON_Roman_tests.ipynb). Input: STZ's
transient_lightcurve document (fluxes with their zero points, band names, MJDs). The conversion to
SELDON's format is here, not in STZ, so a new model never needs an STZ deploy:
  - flux and flux error are rescaled from each point's zero point to SELDON's 27.5
  - band names are looked up, lower-cased, in the model's own band list (it knows the Roman WFI filters,
    LSST, DES, PS1 and ZTF); points in bands it doesn't know are left out and listed in the manifest
  - times are MJDs; the model works in days since the first point

The image fixes the code (SELDON_REF), the weights config and its revision (SELDON_MODEL_CONFIG,
SELDON_WEIGHTS_REVISION); SELDON_MODEL_DIR is where the Dockerfile put the weights.
"""
import logging
import os
import time
from pathlib import Path

from plugins.base import SUCCESSFUL, Outcome, Plugin

log = logging.getLogger(__name__)

PLUGIN_VERSION = 'seldon-plugin 1'
SELDON_ZP = 27.5
FORECAST_POINTS = 100   # per band
FORECAST_PADDING = 10.0  # days before the first and after the last point
DETECTION_SNR = 5.0     # as in the notebook


class SeldonPlugin(Plugin):
    name = 'seldon'

    def __init__(self):
        self.experiment = None
        self.warn_min_points = int(os.environ.get('SELDON_WARN_MIN_POINTS', '5'))

    def version(self):
        return {'plugin': PLUGIN_VERSION,
                'seldon_ref': os.environ.get('SELDON_REF', ''),
                'model_config': os.environ.get('SELDON_MODEL_CONFIG', ''),
                'weights_revision': os.environ.get('SELDON_WEIGHTS_REVISION', '')}

    def load(self):
        """Load the model once, on CPU, without its training data (setup_from_data = False)."""
        os.environ.setdefault('TORCH_COMPILE_DISABLE', '1')
        import pytorch_lightning as pl
        import torch
        from omegaconf import OmegaConf
        from TAE.datasets.dataset_factory import get_module as get_dataset
        from TAE.experiments.factory import get_module as get_experiment
        from TAE.models.factory import get_module as get_model

        started = time.time()
        folder = Path(os.environ['SELDON_MODEL_DIR'])
        config = OmegaConf.to_container(OmegaConf.load(folder / 'hparams.yaml'))
        pl.seed_everything(config['logging_params']['manual_seed'])
        config['dataset']['config']['setup_from_data'] = False
        model = get_model(config['model_params']['name'], config['model_params']['config'])
        data = get_dataset(config['dataset']['name'], config['dataset']['config'])
        experiment = get_experiment(config['exp_params']['name'],
                                    {'model': model, 'data': data, **config['exp_params']['config']})
        checkpoint = next((folder / 'checkpoints').glob('*.ckpt'))
        experiment.load_state_dict(torch.load(checkpoint, map_location='cpu', weights_only=False)['state_dict'])
        experiment.eval()
        self.experiment, self.torch = experiment, torch
        self.bandpass = experiment.model.embedder.band_embedding.bandpass
        # class index -> name ('Unknown' is -1: not an output)
        self.class_names = {i: name for name, i in experiment.class_map.items() if i >= 0}
        log.info('SELDON loaded in %.1fs from %s', time.time() - started, folder.name)

    def run(self, documents):
        return [self.run_one(document) for document in documents]

    # --- one light curve --------------------------------------------------------------------------

    def convert(self, points):
        """STZ points -> (rows SELDON can use, [skipped band names]). Each row: mjd, flux, flux_err (at
        zero point 27.5), band index, STZ band name."""
        rows, skipped = [], set()
        for mjd, band, flux, flux_err, zp in zip(points['mjd'], points['band'], points['flux'],
                                                 points['flux_err'], points['zp']):
            try:
                index = self.bandpass[band.lower()]
            except KeyError:
                skipped.add(band)
                continue
            scale = 10 ** (-0.4 * (zp - SELDON_ZP))
            rows.append((mjd, flux * scale, flux_err * scale, index, band))
        rows.sort()
        return rows, sorted(skipped)

    def run_one(self, document):
        torch = self.torch
        rows, skipped = self.convert(document['points'])
        extra = {'points_in': len(document['points']['id']), 'points_used': len(rows), 'skipped_bands': skipped}
        if not rows:
            return Outcome.failed('No points in bands SELDON knows (%s).' % ', '.join(skipped), **extra)

        mjd0 = rows[0][0]
        with torch.no_grad():
            time_ = torch.tensor([[r[0] - mjd0 for r in rows]], dtype=torch.float32)
            flux = torch.tensor([[r[1] for r in rows]], dtype=torch.float32)
            flux_err = torch.tensor([[r[2] for r in rows]], dtype=torch.float32)
            band = torch.tensor([[r[3] for r in rows]], dtype=torch.long)
            embeddings = self.experiment.model(
                flux_nn=flux, flux_error_nn=flux_err, time_nn=time_, band_idx=band,
                detection_flag=flux / (flux_err + 1e-6) > DETECTION_SNR,
                mask=torch.ones_like(flux, dtype=torch.bool), class_idx=torch.zeros(1, dtype=torch.long))
            probs = self.experiment.model.predict_class(embeddings['memory'], probs=True)[0].tolist()
            t_bounds = (time_.min(dim=1).values - FORECAST_PADDING, time_.max(dim=1).values + FORECAST_PADDING)
            curve = self.experiment.predict_light_curve(
                embeddings['z_mean'], torch.linspace(0, 1.0, FORECAST_POINTS),
                torch.arange(self.experiment.model.embedder.band_embedding.num_bands), t_bounds=t_bounds,
                memory=embeddings['memory'] if self.experiment.model.from_memory else None)

        # the model curve in the bands the transient was observed in, in MJD, at zero point 27.5
        forecast = {}
        for name, index in sorted({(r[4], r[3]) for r in rows}):
            forecast[name] = {
                'mjd': [round(mjd0 + float(t), 4) for t in curve['time_grid'][0][index]],
                'flux': [round(float(f), 4) for f in curve['flux_pred'][0][index]],
                'flux_err': [round(float(e), 4) for e in curve['flux_error_pred'][0][index]],
            }
        warnings = []
        if len(rows) < self.warn_min_points:
            warnings.append('Too few points for a useful fit (%d; SELDON needs at least 1, and works best '
                            'with %d or more).' % (len(rows), self.warn_min_points))
        result = {
            'class_probs': {self.class_names[i]: round(p, 6) for i, p in enumerate(probs) if i in self.class_names},
            'redshift': round(float(curve['redshift_pred'][0][0]), 5),
            'forecast': {'zp': SELDON_ZP, 'bands': forecast},
            'embedding': [round(float(v), 6) for v in embeddings['z_mean'][0]],
            'points_used': len(rows),
            'warnings': warnings,
        }
        return Outcome(SUCCESSFUL, result, '', extra)

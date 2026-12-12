"""Opt-in numeric portal geometry; image contents and peer information are never logged."""
import json
import logging
import os


LOGGER = logging.getLogger('Beamer.portal_image')


def enabled():
    return os.environ.get('BEAMER_PORTAL_IMAGE_DEBUG') == '1'


def record(renderer, operation, device_basis, oval_bounds_px):
    if not enabled():
        return
    frame, basis = operation[2], operation[5]
    bounds = [float(value) for value in oval_bounds_px]
    LOGGER.setLevel(logging.DEBUG)
    LOGGER.debug('portal_image %s', json.dumps(dict(
        renderer=renderer, screen_units='logical-points',
        screen_origin=list(basis[:2]), screen_right=list(basis[2:4]), screen_bottom=list(basis[4:]),
        device_origin_px=list(device_basis[0]), device_right_px=list(device_basis[1]),
        device_bottom_px=list(device_basis[2]), frame_px=[frame.width, frame.height],
        oval_bounds_px=bounds, oval_px=bounds[2:]), separators=(',', ':')))


def file_sink(path):
    if not enabled():
        return
    from logging.handlers import RotatingFileHandler
    path = path.resolve()
    if any(isinstance(handler, RotatingFileHandler) and handler.baseFilename == str(path)
           for handler in LOGGER.handlers):
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(path, maxBytes=1024*1024, backupCount=3, encoding='utf-8')
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
    LOGGER.addHandler(handler)
    LOGGER.setLevel(logging.DEBUG)
    LOGGER.propagate = False

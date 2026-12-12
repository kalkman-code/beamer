from core.tests.swirl_gate_raster_probe import SwirlGateRasterTests as _RasterTests


class SwirlGateNotchTests(_RasterTests):
    backend = "qt"


del _RasterTests

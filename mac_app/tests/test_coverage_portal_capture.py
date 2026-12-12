"""Physical display selection and asynchronous revocation using fake native APIs."""

import threading
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock

from core.portal_peek import Frame, MAX_BYTES
from portal_capture_mac import _ScreenCaptureKit


class NativePortalCaptureTests(unittest.TestCase):
    def native(self, identifiers=(7,)):
        native = _ScreenCaptureKit.__new__(_ScreenCaptureKit)
        native._cancel = threading.Event()
        native.safe = Mock(return_value=True)
        native.available = Mock(return_value=True)
        native.q = NS(CGDisplayIsActive=lambda _id: True, CGDisplayIsOnline=lambda _id: True,
            CGDisplayIsAsleep=lambda _id: False, CGDisplayVendorNumber=lambda _id: 1,
            CGDisplayModelNumber=lambda _id: 1,
            CGDisplayBounds=lambda _id: NS(origin=NS(x=-200, y=100), size=NS(width=1920, height=1080)))
        displays = [NS(displayID=lambda identifier=identifier: identifier) for identifier in identifiers]
        config, filters = Mock(), Mock()
        def content(_desktop, _onscreen, completed):
            completed(NS(displays=lambda: displays), None)
        def screenshot(_filter, _config, completed):
            completed('synthetic-image', None)
        native.sc = NS(
            SCShareableContent=NS(
                getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_=content),
            SCContentFilter=filters,
            SCStreamConfiguration=NS(alloc=lambda: NS(init=lambda: config)),
            SCScreenshotManager=NS(captureImageWithFilter_configuration_completionHandler_=Mock(side_effect=screenshot)))
        frame = Frame(b'synthetic-encoded-frame', 160, 96, 'jpeg')
        native._encode = Mock(return_value=frame)
        return native, config, filters, displays, frame

    def test_physical_crop_uses_local_coordinates_and_a_bounded_thumbnail(self):
        native, config, filters, displays, frame = self.native()
        self.assertEqual(native.capture((-100, 200, 320, 192)), frame)
        filters.alloc().initWithDisplay_excludingWindows_.assert_called_once_with(displays[0], [])
        config.setSourceRect_.assert_called_once_with(((100, 100), (320, 192)))
        config.setWidth_.assert_called_once_with(160)
        config.setHeight_.assert_called_once_with(96)
        config.setShowsCursor_.assert_called_once_with(False)

    def test_ambiguous_or_owned_virtual_display_never_starts_a_screenshot(self):
        native, _config, filters, _displays, _frame = self.native((7, 8))
        self.assertIsNone(native.capture((-100, 200, 160, 96)))
        filters.alloc.assert_not_called()
        native, _config, filters, _displays, _frame = self.native()
        native.q.CGDisplayVendorNumber = lambda _id: 505
        native.q.CGDisplayModelNumber = lambda _id: 0xB160
        self.assertIsNone(native.capture((-100, 200, 160, 96)))
        filters.alloc.assert_not_called()

    def test_permission_loss_before_image_callback_discards_the_image(self):
        native, _config, _filters, _displays, _frame = self.native()
        def screenshot(_filter, _config, completed):
            native.available.return_value = False
            completed('synthetic-image', None)
        native.sc.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_.side_effect = screenshot
        self.assertIsNone(native.capture((-100, 200, 160, 96)))
        native._encode.assert_not_called()

    def test_native_encoding_rejects_oversize_images_and_failed_or_oversize_jpegs(self):
        native = _ScreenCaptureKit.__new__(_ScreenCaptureKit)
        data = bytearray(b'jpeg')
        destination = object()
        native.foundation = NS(NSMutableData=NS(data=lambda: data))
        native.q = NS(CGImageGetWidth=Mock(return_value=160), CGImageGetHeight=lambda _image: 96,
            CGImageDestinationCreateWithData=Mock(return_value=destination),
            CGImageDestinationAddImage=Mock(), CGImageDestinationFinalize=Mock(return_value=True),
            kCGImageDestinationLossyCompressionQuality='quality')
        self.assertEqual(native._encode('image'), Frame(b'jpeg', 160, 96, 'jpeg'))
        native.q.CGImageGetWidth.return_value = 161
        self.assertIsNone(native._encode('image'))
        native.q.CGImageGetWidth.return_value = 160
        native.q.CGImageDestinationFinalize.return_value = False
        self.assertIsNone(native._encode('image'))
        native.q.CGImageDestinationFinalize.return_value = True
        data.extend(bytes(MAX_BYTES))
        self.assertIsNone(native._encode('image'))

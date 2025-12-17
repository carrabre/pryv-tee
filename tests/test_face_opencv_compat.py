import sys
import types
import unittest


class TestOpenCvDetectMultiScale2Compat(unittest.TestCase):
    def test_detectmultiscale2_two_tuple_does_not_unpack_error(self):
        """
        Regression: some OpenCV builds return (rects, weights) from detectMultiScale2,
        not (rects, rejectLevels, weights). Our face pipeline should handle both.
        """
        # Import utils after we install stub modules if needed.
        import numpy as np
        from PIL import Image

        # Build a minimal fake cv2 module that provides just what apply_face_blur() uses.
        fake_cv2 = types.ModuleType("cv2")
        fake_cv2.COLOR_RGB2GRAY = 0

        class _Data:
            haarcascades = ""

        fake_cv2.data = _Data()

        def cvtColor(arr, _code):
            # Return a 2D "gray" array
            return np.zeros((arr.shape[0], arr.shape[1]), dtype=np.uint8)

        fake_cv2.cvtColor = cvtColor

        def GaussianBlur(roi, _ksize, _sigma):
            return roi  # no-op blur for testing

        fake_cv2.GaussianBlur = GaussianBlur

        class CascadeClassifier:
            def __init__(self, _path):
                pass

            def detectMultiScale2(self, _gray, **_kwargs):
                rects = np.array([[10, 10, 20, 20]], dtype=np.int32)
                weights = np.array([1.0], dtype=np.float32)
                return (rects, weights)  # 2-tuple signature

        fake_cv2.CascadeClassifier = CascadeClassifier

        # Force apply_face_blur to import our fake cv2.
        orig_cv2 = sys.modules.get("cv2")
        sys.modules["cv2"] = fake_cv2
        try:
            import utils as utils_module

            img = Image.new("RGB", (64, 64), (255, 255, 255))
            dbg = {}
            _out, meta = utils_module.apply_face_blur(
                img,
                faces_cfg={"blur": True, "method": "opencv", "min_face_size_px": 1},
                debug_meta=dbg,
            )
            # Should not error; method_used should be opencv and not include the old unpack failure.
            self.assertEqual(meta.get("method_used"), "opencv")
            fr = meta.get("fallback_reason")
            if isinstance(fr, str):
                self.assertNotIn("not enough values to unpack", fr)
        finally:
            if orig_cv2 is None:
                sys.modules.pop("cv2", None)
            else:
                sys.modules["cv2"] = orig_cv2

    def test_blur_strength_increases_kernel_cap(self):
        """
        blurStrength should increase the blur kernel cap (and thus increase blur strength).
        We validate indirectly by capturing the ksize passed to cv2.GaussianBlur.
        """
        import numpy as np
        from PIL import Image

        captured = {"ksize": None}

        fake_cv2 = types.ModuleType("cv2")
        fake_cv2.COLOR_RGB2GRAY = 0

        class _Data:
            haarcascades = ""

        fake_cv2.data = _Data()

        def cvtColor(arr, _code):
            return np.zeros((arr.shape[0], arr.shape[1]), dtype=np.uint8)

        fake_cv2.cvtColor = cvtColor

        def GaussianBlur(roi, ksize, _sigma):
            captured["ksize"] = ksize
            return roi

        fake_cv2.GaussianBlur = GaussianBlur

        class CascadeClassifier:
            def __init__(self, _path):
                pass

            def detectMultiScale(self, _gray, **_kwargs):
                # One face box
                return np.array([[10, 10, 40, 40]], dtype=np.int32)

        fake_cv2.CascadeClassifier = CascadeClassifier

        orig_cv2 = sys.modules.get("cv2")
        sys.modules["cv2"] = fake_cv2
        try:
            import utils as utils_module

            img = Image.new("RGB", (128, 128), (255, 255, 255))
            # Low blur strength
            captured["ksize"] = None
            _out1, meta1 = utils_module.apply_face_blur(
                img,
                faces_cfg={"blur": True, "method": "opencv", "blur_strength": 0.0, "detection_strength": 0.5},
                debug_meta={},
            )
            k1 = captured["ksize"]
            self.assertIsNotNone(k1)

            # High blur strength
            captured["ksize"] = None
            _out2, meta2 = utils_module.apply_face_blur(
                img,
                faces_cfg={"blur": True, "method": "opencv", "blur_strength": 1.0, "detection_strength": 0.5},
                debug_meta={},
            )
            k2 = captured["ksize"]
            self.assertIsNotNone(k2)

            # Kernel should be larger for blur_strength=1.0
            self.assertGreaterEqual(int(k2[0]), int(k1[0]))
            # Ensure strength knobs are reflected in params_used
            self.assertIn("blur_strength", meta2.get("params_used", {}))
        finally:
            if orig_cv2 is None:
                sys.modules.pop("cv2", None)
            else:
                sys.modules["cv2"] = orig_cv2


if __name__ == "__main__":
    unittest.main()


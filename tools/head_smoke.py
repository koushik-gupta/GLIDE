"""Run FaceMesh against a packaged still test fixture without a physical camera."""
from importlib.util import find_spec
from pathlib import Path
import sys

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ai" / "src"))
from head.pose import estimate
from tracker import HybridTracker


def main():
    fixture = Path(find_spec("skimage").origin).parent / "data" / "astronaut.png"
    image = cv2.imread(str(fixture))[5:240, 118:353]
    for iris in (False, True):
        tracker = HybridTracker(enable_hands=False, refine_landmarks=iris)
        try:
            for light in (1., .5):
                for width in (480, 384):
                    crop = cv2.resize(cv2.convertScaleAbs(image, alpha=light), (width, width))
                    p = (480 - width) // 2
                    padded = cv2.copyMakeBorder(crop, p, p, p + 80, p + 80, cv2.BORDER_CONSTANT)
                    frame = tracker.process_image(padded)
                    pose = estimate(frame)
                    if pose is None or len(frame.face_landmarks) != (478 if iris else 468):
                        raise RuntimeError(f"No usable pose for {iris=}, {light=}, {width=}")
                    print(f"{iris=} {light=} {width=} quality={pose.confidence:.3f}")
        finally:
            tracker.stop()


if __name__ == "__main__":
    main()

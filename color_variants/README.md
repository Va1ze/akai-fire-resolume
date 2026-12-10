# Clip Color Algorithm Variants

Each Python file exports the same `dominant_rgb_from_image(body)` function and
`ClipColorExtractionError` exception. The running application cycles through
these algorithms with the Fire's Browser button.

- `vibrant_cluster.py`: discards near-black pixels and favors saturated color
  buckets. Best first test for dark clips with a distinct colored subject.
  Active by default when the device starts.
- `bright_region.py`: averages the brightest third of pixels and raises the
  result toward a brighter LED value. Best test for dark footage with varied
  colors or neutral highlights.
- `lift_dominant.py`: finds the most frequent coarse RGB color and applies a
  gamma lift. Best test when retaining the dominant clip hue matters most.
- `oklab_cluster.py`: clusters pixels in perceptual Oklab space and averages the
  largest informative cluster. Baseline option with the most stable hue.

The application still applies its own LED brightness scaling in `grid.py`, so
these variants only change the extracted RGB color, not the LED animation.

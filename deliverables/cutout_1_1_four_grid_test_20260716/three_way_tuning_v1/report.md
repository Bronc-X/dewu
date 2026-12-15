# Cutout 1.1 Green-Screen Three-Way Comparison

## Experiment

- GPU: NVIDIA GeForce RTX 3060 Laptop GPU
- Input size: 1024
- One Cutout 1.1 pass over the complete four-grid image.
- All methods use the exact same Cutout alpha prediction.

## Methods

- A: conservative edge despill plus light alpha cleanup.
- B: constrained foreground reconstruction using a fitted green-screen field.
- C: Cutout/chroma hybrid alpha refinement plus local foreground color propagation.

## Automatic Ranking

| Rank | Method | Score | Green mean | Green >15% | Magenta gain | Alpha area | Detail ratio |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | C_hybrid_refine | 54.592 | 32.016 | 68.011 | 7.592 | 0.9970 | 1.0383 |
| 2 | B_screen_unmix | 49.557 | 32.580 | 67.967 | 7.028 | 0.9989 | 1.0673 |
| 3 | A_edge_despill | 48.862 | 24.225 | 59.694 | 15.383 | 0.9986 | 1.1413 |

The automatic score is a screening aid, not ground truth. Final selection must use the
light, dark, magenta, real-background, and worst-edge zoom comparison images.

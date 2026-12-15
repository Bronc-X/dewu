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
| 1 | A_edge_despill | 76.599 | 10.811 | 27.007 | 0.142 | 0.9983 | 1.2613 |
| 2 | C_hybrid_refine | 76.211 | 11.967 | 30.769 | 0.346 | 0.9919 | 0.7464 |
| 3 | B_screen_unmix | 69.836 | 14.286 | 36.580 | 0.748 | 0.9987 | 1.3354 |

The automatic score is a screening aid, not ground truth. Final selection must use the
light, dark, magenta, real-background, and worst-edge zoom comparison images.

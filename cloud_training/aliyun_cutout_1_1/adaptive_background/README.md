# Adaptive AI Background Start

## Decision

Do not train a background foundation model from scratch on the free A10. Use:

1. Cutout 1.1 to produce a clean RGBA subject.
2. Subject geometry and pose analysis to select safe scene constraints.
3. Alibaba Model Studio `wanx-background-generation-v2` with
   `model_version=v3` as the first teacher and production baseline.
4. Existing product-preservation and visual-QA checks to reject candidates.
5. Human feedback to train a small scene selector and candidate ranker on A10.

This route targets usable image quality first. A foundation-model LoRA is deferred
until there are at least 3,000 approved subject/background pairs.

## Seed Batch

`build_teacher_requests.py` prepares:

- 48 subjects
- 2 pose-compatible scene requests per subject
- 4 candidates per request
- 384 candidate images total

The current official allowance shown for the background-generation model is
500 images. After the allowance, the listed price is CNY 0.08 per generated
image. The request builder does not call the API or spend money.

## Training Target

The A10 training target for this phase is a lightweight ranker, not the image
generator. Each candidate record should contain:

- subject ID and immutable product/identity constraints
- alpha geometry, pose, support requirement, and scene level
- prompt, seed, reference scene, and provider model version
- edge, lighting, scale, grounding, and product-consistency scores
- human decision: pass, review, or fail

The first ranker can use frozen image/text embeddings plus a small MLP. It should
predict acceptance probability and risk tags. Promote it only after a held-out
set shows fewer bad top-1 selections than the current rule-based matcher.

## Required External Configuration

The Wanx background endpoint requires:

- Alibaba Model Studio workspace ID
- `DASHSCOPE_API_KEY`
- publicly accessible subject RGBA URLs, normally temporary OSS URLs

Keep these values outside Git. The generated request file intentionally leaves
the URL and credential-dependent fields empty.

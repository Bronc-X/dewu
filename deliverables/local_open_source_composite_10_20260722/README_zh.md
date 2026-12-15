# Cutout 1.1 + 本地合成 + Codex Image 2 背景：10 图正式跑批

日期：2026-07-22

## 本轮输入

- Cutout 版本：Cutout 1.1 的真实透明 PNG 输出
- 输入数量：10 张，编号 `000003` 到 `000012`
- 主体原始分辨率：`3000 x 4498`
- 背景生成：Codex 内置 GPT Image 2，10 次独立生成
- 背景分辨率：`1024 x 1536`

## 工作流

1. 保存原始 Cutout 1.1 RGBA。
2. 对透明边缘执行自动白边/绿边恢复。
3. 将原始 Cutout 中 Alpha `>= 250` 的主体核心 RGB 覆盖回处理结果，并将核心 Alpha 提升到 `255`，避免背景渗入主体。
4. 对背景执行 cover 裁切、色温、亮度、清晰度和颗粒匹配。
5. 按真实主体底部接触区域生成投影、环境遮蔽和接触阴影三层阴影。
6. 输出最终图并执行主体不变、背景替换、边缘、接触阴影和清晰度 QA。
7. 生成每张图的中间产物、`qa.json`、批次 `manifest.json` 和总览图。

## 运行命令

```powershell
python scripts/run_local_composite_batch.py `
  --subjects-dir deliverables/local_open_source_composite_10_20260722/subjects `
  --backgrounds-dir deliverables/local_open_source_composite_10_20260722/backgrounds `
  --output-dir deliverables/local_open_source_composite_10_20260722/results `
  --background-generation-calls 10 `
  --background-source codex_image_gen
```

## 结果

批次状态为 `review`：

- `6` 张自动通过。
- `4` 张进入人工复核。
- `0` 张主体核心变化失败。
- 10 张的 `raw_opaque_core_max_abs_delta` 均为 `0`。

进入复核的图片是 `000009`、`000010`、`000011`、`000012`。原因是这些原图属于近景或半身构图，自动系统无法把“画面底部”可靠解释为真实地面，因此没有把接触阴影作为通过条件；其中 `000009` 还被标记为背景清晰度偏软。它们不代表主体被改动。

## 交付文件

- `backgrounds/`：10 张 Codex Image 2 空背景。
- `subjects/`：10 张 Cutout 1.1 原始透明主体。
- `results/<input_id>/final.png`：最终合成图。
- `results/<input_id>/cutout11_source_rgba.png`：原始 Cutout 1.1。
- `results/<input_id>/edge_restored_rgba.png`：边缘恢复中间图。
- `results/<input_id>/matched_background.png`：光学匹配后的背景。
- `results/<input_id>/composite.png`：未加三层阴影的合成图。
- `results/<input_id>/qa.json`：单张 QA 和中间指标。
- `results/manifest.json`：批次清单和模型调用统计。
- `results/review_contact_sheet.jpg`：10 张最终图总览。

## 调用统计

本轮的 Cutout 1.1 输入已经提前准备好，因此本轮新增模型调用为：

- Cutout：`0`
- 背景：`10`
- 合计：`10`

如果把“从原始绿幕图重新执行 Cutout 1.1”也纳入生产计费，则应在此基础上再加上实际 Cutout 调用次数；本轮没有伪造或重复计算这一项。

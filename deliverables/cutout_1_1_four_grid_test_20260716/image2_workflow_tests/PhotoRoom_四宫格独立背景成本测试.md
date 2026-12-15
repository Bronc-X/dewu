# PhotoRoom 四宫格独立背景与成本测试

测试日期：2026-07-16

## 2026-07-16 官方资料复查后的修正结论

之前“PhotoRoom 官方只描述单张输入图”的说法已经不完整。当前官方资料已经明确提供两类多图能力：

1. [Photo Composition API](https://www.photoroom.com/api/composition) 明确写明可将 `2+` 张商品图合成一张视觉图，并控制位置、缩放、阴影和背景。
2. [Preview Templating mode](https://docs.photoroom.com/image-editing-api-plus-plan/preview-templating-mode) 支持模板中的多个可替换图片图层，目前最多 10 张。

但这两项能力仍不等于本次设想的精确工作流：

- 官方没有承诺会把“一张已经拼好的 2×2 四宫格”自动识别成四个独立格子。
- 官方没有提供左上、右上、左下、右下四套独立 AI Background 提示词参数。
- Composition API 的官方定位是把多个商品合成一张统一视觉图，并让它们共享协调的背景，而不是生成四张可独立重试的背景图。
- Templating 可以固定四格位置并替换多个图片图层，但文档展示的是一个模板级 AI 背景，没有说明每个图片图层可拥有独立 AI 背景。
- 标准 [AI Backgrounds](https://docs.photoroom.com/image-editing-api-plus-plan/ai-backgrounds) 请求仍是一个 `imageFile`、一个 `background.prompt` 和一张输出图，并会围绕“main subject”扩写提示词。

因此，当前最准确的表述是：

> PhotoRoom 官方已经支持“多张输入合成一张图”，但仍未官方支持或保证“把一张四宫格当作四个独立任务，各自生成不同背景，再按格切回”。

这个四格独立背景方案仍然需要真实 API A/B 测试，不能只凭官方 Composition API 页面判定可用。

## 这次实际验证了什么

目标是把一次 Cutout 1.1 得到的四宫格拆成四个透明主体，然后比较两种背景生成方式：

1. 四个主体分别参考、分别生成背景：背景模型调用 4 次。
2. 一次生成一张 2×2 背景图，四个格子使用不同场景：背景模型调用 1 次。

两种方式最终都由本地 alpha 合成，生成模型不改人物主体。

## 实测结果

### 四次背景调用

- 左上：暖灰褐时装棚，给抬手姿势保留上方空间。
- 右上：冷色石板蓝画廊，匹配眼镜和手扶腰姿势。
- 左下：暖色象牙白与陶土拱门空间，匹配较完整的站姿。
- 右下：象牙白墙面与柔光纱帘，匹配白色半透明上衣。

输出目录：

`individual_matched_outputs/`

四宫格总览：

`individual_matched_outputs/individual_backgrounds_four_grid.png`

### 一次背景调用

同一个提示词中明确指定四格的位置和背景风格，模型一次生成了：

- 左上暖灰褐棚拍；
- 右上石板蓝画廊；
- 左下暖色拱门；
- 右下象牙白纱帘。

输出：

`one_call_four_backgrounds_output_shadow/01_four_distinct_backgrounds_one_call_composite.png`

这说明“一次生成四格不同背景，再本地叠回四个主体”在 Image 2 上可行。

## 成本计算

| 方案 | Cutout 调用 | 背景调用 | 总调用 |
|---|---:|---:|---:|
| 四张图片完全独立处理 | 4 | 4 | 8 |
| 四宫格 Cutout，四个背景分别生成 | 1 | 4 | 5 |
| 四宫格 Cutout，一次生成四格背景 | 1 | 1 | 2 |

如果原方案是 8 次，新方案是 2 次，总调用数正好变成四分之一。

如果 Cutout 1.1 在本机运行、不计算调用费用，那么背景生成部分从 4 次变成 1 次，同样是四分之一。

## PhotoRoom 的关键边界

PhotoRoom 当前有三条不同的路径，不能混为一谈：

1. **标准 AI Backgrounds**：一张输入图、一个全局提示词、一张输出图。上传四宫格时，API 可以把它当成一张图接收，但官方没有承诺四格独立理解和控制。
2. **Templating mode**：可以把 4 张透明主体作为 4 个可替换图片图层放进固定 2×2 模板，更适合稳定排版；但没有每格独立 AI 背景的公开参数。
3. **Photo Composition API**：官方明确支持 `2+` 张输入合成一张视觉图，适合商品组合、套装和统一场景；官方描述强调协调背景，不是四格不同场景。

官方 [Image Editing API 定价文档](https://docs.photoroom.com/image-editing-api-plus-plan/pricing) 当前写明 Plus API 每次调用为 `$0.10`，一次调用可组合多个编辑选项；官方定价页也把 Photo Composition 列入 Plus 能力。

不过，公开文档里仍缺少 Composition API 的完整请求示例、四图输入 schema 和四格独立背景行为说明。因此：

- 如果目标只是“4 个主体合成到 1 张统一场景图”，官方多图能力已经成立。
- 如果目标是“1 次调用得到 4 个不同场景，之后切成 4 张独立结果”，四分之一成本仍是实验假设，不是官方服务保证。
- 如果要求每格独立提示、独立重试和稳定交付，当前仍应按 4 次标准 AI Backgrounds 调用预算。

当前本机和项目环境没有配置可用的 `PHOTOROOM_API_KEY`，因此本轮没有产生真实 PhotoRoom API 结果，也没有消耗 PhotoRoom 配额。

## Cutout 绿边复核与修正

本轮确认绿边并不只是 alpha 不准，主要原因是原流程直接把绿幕原图 RGB 和 Cutout alpha 合并，没有做前景颜色恢复或 despill。

四张图在 alpha 过渡带中的原始指标：

- 平均绿色超量 `G - max(R, B)`：`30.584–39.719`
- 绿色超量超过 30 色阶的像素占比：`49.995%–75.427%`

新增的局部后处理只处理 alpha 过渡带和画布边缘的强绿幕像素，主体核心 RGB 保持不变。修正后：

- 过渡带绿色超量超过 30 色阶的像素接近 `0%`
- 主体核心 RGB 平均变化：`0`
- alpha MAE：`0.000698–0.001313`
- 发生可见 alpha 变化的全图像素：`1.822%–3.637%`

PhotoRoom 官方 Remove Background API 也提供 `despill=true`，但官方明确警告：主体上的所有绿色色调都可能被修改。本组素材包含绿色手指装饰和绿色带子，因此正式接入时需要对“全局官方 despill”和“本地边缘限域 despill”做实图比较。

本地测试产物：

- `despill_cutout_edges.py`
- `despill_test_v3/comparison_light.jpg`
- `despill_test_v3/comparison_dark.jpg`
- `despill_test_v3/metrics.json`
- `individual_matched_outputs_despilled/individual_backgrounds_four_grid.png`

## 推荐正式流程

优先测试低成本路径：

1. 固定 2×2 模板拼图。
2. Cutout 1.1 整图调用一次。
3. 执行边缘限域 despill，避免把绿幕 RGB 直接带入生成背景。
4. 优先测试 PhotoRoom Templating 或 Composition API 的 4 个独立图片输入，而不是先拼成一张不可解析的四宫格。
5. 同时保留“整张透明四宫格 + 一个分区提示词”的低成本实验组。
6. 返回后按固定坐标切成四张。
7. 对失败格子单独调用标准 AI Backgrounds，不整批重跑。
8. 记录真实调用计费、输出分辨率、格子串扰和每格可控性。

这样理想情况下仍可能是一次 PhotoRoom 调用；最差情况下也可以只补失败格子，但在完成真实 API 测试前不能把一次调用写成正式成本承诺。

## 当前质量问题

- 原始 Cutout 输出有明显绿边；本地后处理已大幅改善，但仍需扩大样本验证毛发、透明白衣和真实绿色商品。
- 一次生成四格背景时，每格有效分辨率约为完整画布的四分之一。
- 四格共享一个提示词，背景风格可以不同，但独立控制能力弱于四次调用。
- 阴影可以本地生成，也可以让 PhotoRoom 生成后再覆盖原始透明主体，防止人物细节被改写。

## 对照产物

- `background_cost_comparison.jpg`
- `individual_matched_outputs/individual_backgrounds_four_grid.png`
- `one_call_four_backgrounds/01_four_distinct_backgrounds_one_call.png`
- `one_call_four_backgrounds_output_shadow/01_four_distinct_backgrounds_one_call_composite.png`

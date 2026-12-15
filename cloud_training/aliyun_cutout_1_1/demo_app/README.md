# 阿里云抠图与自适应背景演示工作台

这是一个独立的、适合现场演示的 FastAPI 工作台。它把三类内容放到一个固定入口：

- 单张完整流程：原图 -> Cutout 1.1 -> AI 背景 -> 云端合成与 QA
- 云端同步、训练状态、产物检查与 100 张固定复核指标
- 100 张 Cutout 1.1 复核画廊
- 10 张自适应背景成片画廊

默认页面只读取已经验证过的演示资产。上传新图片时才启用 GPU 推理；背景生成必须显式配置阿里云 Model Studio 的 `DASHSCOPE_API_KEY`，未配置时页面会清楚显示配置状态，不伪造成功。

## 本地启动

```powershell
python prepare_demo_assets.py `
  --review-root "E:\新建文件夹\cutout_1_1_review_100\baseline_local_checkpoint_100_20260811" `
  --background-root "D:\Toni\code\得物生图\deliverables\adaptive_background_10_20260811" `
  --output-root "demo_assets"
python -m pip install -r requirements.txt
python server.py --host 127.0.0.1 --port 7860
```

## DSW 启动

```bash
python -m pip install -r demo_app/requirements.txt
python demo_app/server.py --host 0.0.0.0 --port 7860
```

DSW 中建议把工作目录设置为上传包根目录，并通过 DSW 的“Web 服务 / 端口 7860”打开页面。

实例重启后可在上传包根目录执行：

```bash
bash start_demo.sh
```

脚本会优先使用 `runs/cutout_1_1_green_white_v2/best.pt`。如果云端续训产物不存在，则回退到已经验证的基线 checkpoint。

## 构建 OSS 静态成果站

```powershell
python build_static_demo.py --archive
```

输出：

- `static_site/`：可直接上传的完整目录
- `static_site.zip`：传输归档
- `static_site/build-manifest.json`：文件数与体积

静态成果站会读取 `demo-data.json`，不需要 Python、CUDA 或 API 密钥。实时上传与推理仍通过 DSW 工作台完成。

## 环境变量

| 变量 | 作用 |
| --- | --- |
| `CUTOUT_DATA_ROOT` | 上传包根目录；默认使用当前目录 |
| `CUTOUT_CHECKPOINT` | Cutout 1.1 checkpoint 路径 |
| `CUTOUT_BIREFNET_DIR` | BiRefNet 本地模型目录 |
| `DASHSCOPE_API_KEY` | 阿里云 Model Studio 生图密钥；只放在 DSW 环境变量 |
| `DASHSCOPE_WORKSPACE_ID` | 可选的 Model Studio workspace |
| `ALIYUN_BACKGROUND_MODEL` | 默认 `wanx-background-generation-v2` |
| `ALIYUN_BACKGROUND_MODEL_VERSION` | 默认 `v3` |
| `DEMO_ASSET_ROOT` | 本地/云端已验证演示资产目录 |

## 演示原则

背景模型只生成空场景板，不接收人物作为重绘对象。最终成片保留 Cutout 1.1 的原始主体像素，再进行光学匹配、接触阴影和 QA。

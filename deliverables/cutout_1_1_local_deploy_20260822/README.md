# Cutout 1.1：RTX 5070 Ti 本地启动

这是一个完整的离线推理包：解压后，不需要下载模型，也不需要训练数据。

## 你需要准备

1. Windows 11。
2. NVIDIA RTX 5070 Ti，显存至少 16 GB。
3. 最新 NVIDIA GeForce 驱动。
4. Python 3.10 或 3.11。安装时勾选 `Add Python to PATH`。

不要安装 CUDA Toolkit。PyTorch 的 CUDA 包自带运行时；5070 Ti 必须使用 CUDA 12.8 或更高版本的 PyTorch，旧的 CUDA 12.1 包不能识别该显卡。

## 一次性安装

在此目录空白处按住 Shift 右键，选择“在此处打开 PowerShell”，完整粘贴执行：

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install torch torchvision --index-url https://download.pytorch.org/whl/cu128
pip install -r .\demo_app\requirements.txt
pip install timm scipy scikit-image kornia einops opencv-python
```

如果电脑只有 Python 3.10，把第一行的 `py -3.11` 改成 `py -3.10`。

## 先检查显卡

仍在已激活的 `.venv` PowerShell 中执行：

```powershell
python -c "import torch; assert torch.cuda.is_available(), 'CUDA 不可用'; print(torch.__version__); print(torch.version.cuda); print(torch.cuda.get_device_name(0)); print(torch.cuda.get_device_capability(0))"
```

只有输出中包含 `NVIDIA GeForce RTX 5070 Ti`，并且最后显示 `(12, 0)`，才继续。

## 启动

```powershell
python -m uvicorn demo_app.server:app --host 127.0.0.1 --port 7860
```

浏览器打开：

```text
http://127.0.0.1:7860
```

停止服务：回到 PowerShell，按 `Ctrl+C`。

## 每次以后启动

```powershell
.\.venv\Scripts\Activate.ps1
python -m uvicorn demo_app.server:app --host 127.0.0.1 --port 7860
```

## 连接本地 Lobe Web UI

训练中心首页可以保存并打开本地服务器上已经安装好的 Lobe Web UI。

最简单的方式是在页面中填写地址，例如：

```text
http://192.168.1.20:28000
```

该地址只保存在当前浏览器。也可以在启动服务前预设：

```powershell
$env:CUTOUT_TRAINING_UI_NAME = "Lobe Web UI"
$env:CUTOUT_TRAINING_UI_URL = "http://192.168.1.20:28000"
python -m uvicorn demo_app.server:app --host 127.0.0.1 --port 7860
```

注意：Cutout 1.1 是自定义 PyTorch Alpha 精修模型，不是普通生图 LoRA。Lobe 必须能够调用本包的 `train_refiner.py` 才能真正执行 Cutout 训练；未完成适配前，它只作为训练任务入口和管理页面。

## 服务验证

另开一个 PowerShell：

```powershell
Invoke-RestMethod http://127.0.0.1:7860/api/health
```

结果必须同时满足：

- `device` 为 `cuda`
- `gpu` 显示 `NVIDIA GeForce RTX 5070 Ti`
- `checkpoint_ready` 为 `True`
- `birefnet_ready` 为 `True`

## 出错时只看这一条

若出现 `sm_120 is not compatible`、`device` 为 `cpu` 或 GPU 自检失败，删除 `.venv` 后从“一次性安装”重新执行；不要安装或继续使用 `cu121` / `torch==2.5.1`。

```powershell
Remove-Item .venv -Recurse -Force
```

若 `nvidia-smi` 命令不存在或识别不到显卡，先从 NVIDIA 官网安装/更新显卡驱动，再重新执行上述安装。

## 包内模型

- `models\BiRefNet_HR-matting\model.safetensors`：BiRefNet 主体分割基座
- `checkpoints\cutout_1_1_best.pt`：Cutout 1.1 边缘精修权重

服务默认从上述相对路径加载，无需设置环境变量。

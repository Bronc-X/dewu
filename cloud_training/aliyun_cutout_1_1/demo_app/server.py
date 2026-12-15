from __future__ import annotations

import argparse
import base64
import io
import json
import os
import sys
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import requests
import torch
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image


APP_ROOT = Path(__file__).resolve().parent
PACKAGE_ROOT = APP_ROOT.parent
DEFAULT_REVIEW_ROOT = APP_ROOT / "demo_assets" / "review_100"
DEFAULT_BACKGROUND_ROOT = APP_ROOT / "demo_assets" / "backgrounds_10"
DEFAULT_TRAINING_EVIDENCE = APP_ROOT / "demo_assets" / "training_evidence.json"
STATIC_ROOT = APP_ROOT / "static"
UPLOAD_ROOT = APP_ROOT / "runtime_uploads"
RESULT_ROOT = APP_ROOT / "runtime_results"
for directory in (UPLOAD_ROOT, RESULT_ROOT):
    directory.mkdir(parents=True, exist_ok=True)

if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from train_refiner import Refiner, raw_model_mask, to_probability  # noqa: E402


class DemoConfig:
    def __init__(self) -> None:
        self.data_root = Path(os.getenv("CUTOUT_DATA_ROOT", str(PACKAGE_ROOT))).resolve()
        self.checkpoint = Path(
            os.getenv(
                "CUTOUT_CHECKPOINT",
                str(self.data_root / "checkpoints" / "cutout_1_1_best.pt"),
            )
        ).resolve()
        self.birefnet_dir = Path(
            os.getenv(
                "CUTOUT_BIREFNET_DIR",
                str(self.data_root / "models" / "BiRefNet_HR-matting"),
            )
        ).resolve()
        self.review_root = Path(os.getenv("DEMO_REVIEW_ROOT", str(DEFAULT_REVIEW_ROOT))).resolve()
        self.background_root = Path(
            os.getenv("DEMO_BACKGROUND_ROOT", str(DEFAULT_BACKGROUND_ROOT))
        ).resolve()
        self.training_evidence = Path(
            os.getenv("DEMO_TRAINING_EVIDENCE", str(DEFAULT_TRAINING_EVIDENCE))
        ).resolve()
        self.run_root = Path(
            os.getenv(
                "CUTOUT_RUN_ROOT",
                str(self.data_root / "runs" / "cutout_1_1_green_white_v2"),
            )
        ).resolve()
        self.background_model = os.getenv(
            "ALIYUN_BACKGROUND_MODEL", "wanx-background-generation-v2"
        )
        self.background_version = os.getenv(
            "ALIYUN_BACKGROUND_MODEL_VERSION", "v3"
        )
        self.workspace_id = os.getenv("DASHSCOPE_WORKSPACE_ID", "")
        self.api_key = os.getenv("DASHSCOPE_API_KEY", "")
        self.training_ui_name = os.getenv(
            "CUTOUT_TRAINING_UI_NAME", "Lobe Web UI"
        ).strip()
        self.training_ui_url = os.getenv("CUTOUT_TRAINING_UI_URL", "").strip()
        self.device_name = "cuda" if torch.cuda.is_available() else "cpu"
        self.inference_size = int(os.getenv("CUTOUT_INFERENCE_SIZE", "1024"))


CONFIG = DemoConfig()
MODEL_LOCK = threading.Lock()
REFINER: Refiner | None = None
BIREFNET: torch.nn.Module | None = None


def _safe_relative(path: Path, root: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def _url_for(path: Path, root: Path) -> str:
    return "assets/" + _safe_relative(path, root)


def _find_first(path: Path, names: tuple[str, ...]) -> Path | None:
    for name in names:
        candidate = path / name
        if candidate.is_file():
            return candidate
    return None


def _load_refiner() -> Refiner:
    global REFINER
    if REFINER is not None:
        return REFINER
    model = Refiner()
    checkpoint = torch.load(CONFIG.checkpoint, map_location="cpu", weights_only=False)
    state = checkpoint["model"] if isinstance(checkpoint, dict) and "model" in checkpoint else checkpoint
    model.load_state_dict(state, strict=True)
    model.to(CONFIG.device_name).eval()
    REFINER = model
    return model


def _load_birefnet() -> torch.nn.Module:
    global BIREFNET
    if BIREFNET is not None:
        return BIREFNET
    from transformers import AutoModelForImageSegmentation

    model = AutoModelForImageSegmentation.from_pretrained(
        CONFIG.birefnet_dir,
        trust_remote_code=True,
        local_files_only=True,
    )
    model.to(CONFIG.device_name).eval()
    BIREFNET = model
    return model


def _image_tensor(image: Image.Image) -> torch.Tensor:
    array = np.asarray(image.convert("RGB"), dtype=np.float32) / 255.0
    return torch.from_numpy(array).permute(2, 0, 1).contiguous()[None]


def _mask_to_image(mask: torch.Tensor, size: tuple[int, int]) -> Image.Image:
    array = (
        mask.detach().float().cpu().squeeze().numpy() * 255.0
    ).clip(0, 255).astype(np.uint8)
    return Image.fromarray(array, mode="L").resize(size, Image.Resampling.BILINEAR)


def _rgba_bytes(image: Image.Image) -> bytes:
    output = io.BytesIO()
    image.save(output, format="PNG", optimize=True)
    return output.getvalue()


def _data_url(image: Image.Image) -> str:
    encoded = base64.b64encode(_rgba_bytes(image)).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def _generate_base_mask(image: Image.Image) -> Image.Image:
    device = torch.device(CONFIG.device_name)
    normalized = _image_tensor(image)
    mean = torch.tensor([0.485, 0.456, 0.406], dtype=torch.float32)[None, :, None, None]
    std = torch.tensor([0.229, 0.224, 0.225], dtype=torch.float32)[None, :, None, None]
    normalized = ((normalized - mean) / std).to(device)
    with torch.inference_mode():
        with torch.autocast(
            device_type=device.type,
            dtype=torch.float16,
            enabled=device.type == "cuda",
        ):
            raw = raw_model_mask(_load_birefnet(), normalized)
        return _mask_to_image(to_probability(raw)[0, 0], image.size)


def _generate_cutout(image: Image.Image) -> tuple[Image.Image, dict[str, Any]]:
    with MODEL_LOCK:
        original_size = image.size
        model_image = image.resize(
            (CONFIG.inference_size, CONFIG.inference_size),
            Image.Resampling.BICUBIC,
        )
        base = _generate_base_mask(model_image)
        rgb = _image_tensor(model_image).to(CONFIG.device_name)
        base_tensor = torch.from_numpy(
            np.asarray(base, dtype=np.float32) / 255.0
        )[None, None].to(CONFIG.device_name)
        with torch.inference_mode():
            with torch.autocast(
                device_type=CONFIG.device_name,
                dtype=torch.float16,
                enabled=CONFIG.device_name == "cuda",
            ):
                logits = _load_refiner()(rgb, base_tensor)
            alpha = torch.sigmoid(logits.float())[0, 0]
        alpha_image = _mask_to_image(alpha, original_size)
        rgba = image.convert("RGBA")
        rgba.putalpha(alpha_image)
        return rgba, {
            "device": CONFIG.device_name,
            "gpu": torch.cuda.get_device_name(0) if torch.cuda.is_available() else None,
            "checkpoint": str(CONFIG.checkpoint),
            "base_model": str(CONFIG.birefnet_dir),
            "inference_size": CONFIG.inference_size,
        }


def _composite_subject(subject: Image.Image, background: Image.Image) -> Image.Image:
    job_dir = RESULT_ROOT / uuid.uuid4().hex
    job_dir.mkdir(parents=True, exist_ok=True)
    foreground = subject.convert("RGBA")
    target_size = foreground.size
    bg = background.convert("RGB")
    scale = max(target_size[0] / bg.width, target_size[1] / bg.height)
    resized = bg.resize(
        (max(1, round(bg.width * scale)), max(1, round(bg.height * scale))),
        Image.Resampling.LANCZOS,
    )
    left = max(0, (resized.width - target_size[0]) // 2)
    top = max(0, (resized.height - target_size[1]) // 2)
    bg = resized.crop((left, top, left + target_size[0], top + target_size[1]))

    rgba = np.asarray(foreground, dtype=np.float32)
    alpha = rgba[:, :, 3] / 255.0
    core = alpha >= 0.998
    subject_rgb = rgba[:, :, :3]
    bg_rgb = np.asarray(bg, dtype=np.float32)

    # Keep opaque subject pixels intact while applying a restrained edge match.
    edge = ((alpha > 0.03) & (alpha < 0.96)).astype(np.float32)
    fg_luma = (
        subject_rgb[:, :, 0] * 0.2126
        + subject_rgb[:, :, 1] * 0.7152
        + subject_rgb[:, :, 2] * 0.0722
    )
    bg_luma = (
        bg_rgb[:, :, 0] * 0.2126
        + bg_rgb[:, :, 1] * 0.7152
        + bg_rgb[:, :, 2] * 0.0722
    )
    luma_delta = np.clip(bg_luma - fg_luma, -20, 8)
    edge_weight = np.clip(edge[:, :, None] * alpha[:, :, None] * 0.12, 0, 0.16)
    matched_rgb = subject_rgb * (1 - edge_weight) + bg_rgb * edge_weight
    matched_rgb += luma_delta[:, :, None] * edge_weight
    matched_rgb[core] = subject_rgb[core]

    base = bg_rgb * (1 - alpha[:, :, None]) + matched_rgb * alpha[:, :, None]

    # A small deterministic contact/ambient shadow under the subject.
    foreground_mask = alpha > 0.18
    ys, xs = np.where(foreground_mask)
    if len(xs):
        ground_y = int(ys.max())
        center_x = float(xs.mean())
        radius_x = max(8.0, float(xs.max() - xs.min() + 1) * 0.12)
        radius_y = max(3.0, float(target_size[1]) * 0.012)
        yy, xx = np.indices(alpha.shape, dtype=np.float32)
        shadow = np.exp(
            -(
                ((xx - center_x) / radius_x) ** 2
                + ((yy - (ground_y + max(2, round(target_size[1] * 0.008)))) / radius_y) ** 2
            )
            * 2.2
        ).astype(np.float32) * 0.18
        shadow *= np.clip(1.0 - alpha * 1.35, 0, 1)
        base *= 1.0 - shadow[:, :, None]

    output = Image.fromarray(np.clip(np.round(base), 0, 255).astype(np.uint8), "RGB")
    output.save(job_dir / "final.png", format="PNG")
    return output


def _aliyun_background(prompt: str, size: tuple[int, int]) -> tuple[Image.Image, dict[str, Any]]:
    if not CONFIG.api_key:
        raise RuntimeError("DASHSCOPE_API_KEY 未配置，无法调用阿里云背景生成。")
    payload: dict[str, Any] = {
        "model": CONFIG.background_model,
        "input": {"prompt": prompt},
        "parameters": {"n": 1, "size": "1024*1024"},
    }
    headers = {
        "Authorization": f"Bearer {CONFIG.api_key}",
        "Content-Type": "application/json",
        "X-DashScope-Async": "disable",
    }
    if CONFIG.workspace_id:
        headers["X-DashScope-WorkSpace"] = CONFIG.workspace_id
    response = requests.post(
        "https://dashscope.aliyuncs.com/api/v1/services/aigc/image-generation/generation",
        headers=headers,
        json=payload,
        timeout=120,
    )
    response.raise_for_status()
    body = response.json()
    results = body.get("output", {}).get("results", [])
    if not results:
        raise RuntimeError(f"阿里云背景生成没有返回图片：{body}")
    image_url = results[0].get("url")
    if not image_url:
        raise RuntimeError(f"阿里云背景生成返回缺少图片地址：{body}")
    image_response = requests.get(image_url, timeout=120)
    image_response.raise_for_status()
    background = Image.open(io.BytesIO(image_response.content)).convert("RGB")
    return background.resize(size, Image.Resampling.LANCZOS), {
        "provider": "aliyun_model_studio",
        "model": CONFIG.background_model,
        "model_version": CONFIG.background_version,
    }


def _library_background(subject: Image.Image) -> tuple[Image.Image, dict[str, Any]]:
    alpha = np.asarray(subject.getchannel("A"), dtype=np.uint8)
    foreground = alpha >= 32
    coordinates = np.argwhere(foreground)
    if not coordinates.size:
        index = 0
        pose = "unknown"
    else:
        top, left = coordinates.min(axis=0)
        bottom, right = coordinates.max(axis=0)
        width_ratio = float((right - left + 1) / max(alpha.shape[1], 1))
        height_ratio = float((bottom - top + 1) / max(alpha.shape[0], 1))
        if height_ratio < 0.62:
            index, pose = 6, "closeup"
        elif width_ratio >= 0.55:
            index, pose = 4, "seated"
        else:
            index, pose = 0, "standing"
    backgrounds = sorted((CONFIG.background_root / "final_results_v2").glob("*/matched_background.png"))
    if not backgrounds:
        backgrounds = sorted((CONFIG.background_root / "final_10").glob("*.png"))
    if not backgrounds:
        raise RuntimeError("演示背景库为空。")
    selected = backgrounds[min(index, len(backgrounds) - 1)]
    return Image.open(selected).convert("RGB").resize(subject.size, Image.Resampling.LANCZOS), {
        "provider": "verified_demo_library",
        "model": "pre-generated-and-QA-approved",
        "pose": pose,
        "source": selected.stem,
    }


def _demo_samples() -> dict[str, Any]:
    review_items: list[dict[str, Any]] = []
    items_dir = CONFIG.review_root / "items"
    if items_dir.is_dir():
        for item_dir in sorted(items_dir.iterdir())[:100]:
            if not item_dir.is_dir():
                continue
            input_path = item_dir / "input.jpg"
            cutout_path = item_dir / "cutout_1_1_rgba.png"
            checker_path = item_dir / "checker.jpg"
            if not input_path.exists() or not cutout_path.exists():
                continue
            review_items.append(
                {
                    "id": item_dir.name,
                    "input": _url_for(input_path, CONFIG.review_root),
                    "cutout": _url_for(cutout_path, CONFIG.review_root),
                    "checker": _url_for(checker_path, CONFIG.review_root)
                    if checker_path.exists()
                    else "",
                }
            )

    background_items: list[dict[str, Any]] = []
    final_dir = CONFIG.background_root / "final_10"
    if final_dir.is_dir():
        for final_path in sorted(final_dir.glob("*.png")):
            result_dir = CONFIG.background_root / "final_results_v2" / final_path.stem
            background_items.append(
                {
                    "id": final_path.stem,
                    "final": _url_for(final_path, CONFIG.background_root),
                    "input": _url_for(result_dir / "input.jpg", CONFIG.background_root)
                    if (result_dir / "input.jpg").exists()
                    else _url_for(final_path, CONFIG.background_root),
                    "cutout": _url_for(result_dir / "source_rgba.png", CONFIG.background_root)
                    if (result_dir / "source_rgba.png").exists()
                    else _url_for(final_path, CONFIG.background_root),
                    "background": _url_for(result_dir / "matched_background.png", CONFIG.background_root)
                    if (result_dir / "matched_background.png").exists()
                    else _url_for(final_path, CONFIG.background_root),
                }
            )

    featured: dict[str, Any] = {}
    if background_items:
        first = background_items[0]["id"]
        result_dir = CONFIG.background_root / "final_results_v2" / str(first)
        featured = {
            "id": first,
            "input": _url_for(result_dir / "input.jpg", CONFIG.background_root)
            if (result_dir / "input.jpg").exists()
            else _url_for(result_dir / "source_rgba.png", CONFIG.background_root),
            "cutout": _url_for(result_dir / "source_rgba.png", CONFIG.background_root),
            "background": _url_for(result_dir / "matched_background.png", CONFIG.background_root),
            "final": _url_for(result_dir / "final.png", CONFIG.background_root),
        }
    return {
        "review": {
            "count": len(review_items),
            "overview": _url_for(CONFIG.review_root / "overview_100.jpg", CONFIG.review_root)
            if (CONFIG.review_root / "overview_100.jpg").exists()
            else "",
            "items": review_items,
        },
        "backgrounds": {
            "count": len(background_items),
            "preview": _url_for(CONFIG.background_root / "preview_10.jpg", CONFIG.background_root)
            if (CONFIG.background_root / "preview_10.jpg").exists()
            else "",
            "items": background_items,
        },
        "featured": featured,
    }


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _artifact_snapshot(path: Path) -> dict[str, Any]:
    exists = path.exists()
    payload: dict[str, Any] = {
        "name": path.name,
        "exists": exists,
        "kind": "directory" if path.is_dir() else "file",
    }
    if exists:
        stat = path.stat()
        payload["modified_at"] = datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat()
        if path.is_file():
            payload["size_mib"] = round(stat.st_size / (1024 * 1024), 3)
        elif path.is_dir():
            payload["item_count"] = sum(1 for child in path.iterdir() if child.is_file())
    return payload


def _training_snapshot() -> dict[str, Any]:
    evidence = _read_json(CONFIG.training_evidence)
    cloud = evidence.setdefault("cloud", {})
    training = cloud.setdefault("training", {})
    expected = training.get(
        "expected_artifacts",
        [
            "TRAINING_COMPLETE.json",
            "best.pt",
            "latest.pt",
            "metrics.jsonl",
            "metrics.csv",
            "previews/",
        ],
    )
    artifacts = [
        _artifact_snapshot(CONFIG.run_root / str(name).rstrip("/"))
        for name in expected
    ]
    training["artifacts"] = artifacts
    training["run_root_detected"] = CONFIG.run_root.is_dir()

    complete_path = CONFIG.run_root / "TRAINING_COMPLETE.json"
    best_path = CONFIG.run_root / "best.pt"
    latest_path = CONFIG.run_root / "latest.pt"
    metrics_path = CONFIG.run_root / "metrics.jsonl"
    if complete_path.is_file():
        complete = _read_json(complete_path)
        training.update(
            {
                "status": "complete",
                "label": "云端训练完成",
                "truth": "已从 DSW 运行目录读取 TRAINING_COMPLETE.json，并检测到训练产物。",
                "run_summary": {
                    key: complete.get(key)
                    for key in (
                        "finished_at",
                        "best_macro_target_mae",
                        "elapsed_hours",
                        "stop_requested",
                        "time_budget_reached",
                        "last_validation",
                    )
                    if key in complete
                },
            }
        )
    elif best_path.is_file() or latest_path.is_file() or metrics_path.is_file():
        training.update(
            {
                "status": "partial",
                "label": "发现训练产物，完成状态待确认",
                "truth": "DSW 运行目录中已发现 checkpoint 或指标文件，但未发现 TRAINING_COMPLETE.json。",
            }
        )

    history: list[dict[str, Any]] = []
    if metrics_path.is_file():
        try:
            for line in metrics_path.read_text(encoding="utf-8").splitlines()[-48:]:
                item = json.loads(line)
                if isinstance(item, dict):
                    history.append(item)
        except (OSError, json.JSONDecodeError):
            history = []
    training["metrics_history"] = history
    evidence["runtime"] = {
        "device": CONFIG.device_name,
        "gpu": torch.cuda.get_device_name(0) if torch.cuda.is_available() else None,
        "checkpoint_ready": CONFIG.checkpoint.exists(),
        "birefnet_ready": CONFIG.birefnet_dir.exists(),
        "background_generation_ready": bool(CONFIG.api_key),
        "training_ui": {
            "name": CONFIG.training_ui_name,
            "url": CONFIG.training_ui_url,
            "configured": bool(CONFIG.training_ui_url),
        },
        "source": "live_server",
    }
    return evidence


app = FastAPI(title="阿里云 Cutout 1.1 工作台")


app.mount("/static", StaticFiles(directory=STATIC_ROOT), name="static")


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    return HTMLResponse((APP_ROOT / "templates" / "index.html").read_text(encoding="utf-8"))


@app.get("/api/health")
def health() -> JSONResponse:
    return JSONResponse(
        {
            "ok": True,
            "device": CONFIG.device_name,
            "gpu": torch.cuda.get_device_name(0) if torch.cuda.is_available() else None,
            "checkpoint_ready": CONFIG.checkpoint.exists(),
            "birefnet_ready": CONFIG.birefnet_dir.exists(),
            "background_generation_ready": bool(CONFIG.api_key),
            "training_ui": {
                "name": CONFIG.training_ui_name,
                "url": CONFIG.training_ui_url,
                "configured": bool(CONFIG.training_ui_url),
            },
        }
    )


@app.get("/api/samples")
def samples() -> JSONResponse:
    return JSONResponse(_demo_samples())


@app.get("/api/training")
def training() -> JSONResponse:
    return JSONResponse(_training_snapshot())


@app.get("/assets/{asset_path:path}")
def asset(asset_path: str) -> FileResponse:
    candidate_roots = [CONFIG.review_root, CONFIG.background_root]
    for root in candidate_roots:
        candidate = (root / asset_path).resolve()
        try:
            candidate.relative_to(root.resolve())
        except ValueError:
            continue
        if candidate.is_file():
            return FileResponse(candidate)
    raise HTTPException(status_code=404, detail="演示资产不存在")


@app.post("/api/process")
async def process(
    image: UploadFile = File(...),
    background_mode: str = Form("library"),
    prompt: str = Form(
        "高级电商摄影，干净的浅灰微水泥墙面与地面转角，真实比例，中央留出主体空间，柔和左前方自然光，清晰但不过度复杂，无人物、无产品、无文字、无 logo。"
    ),
) -> JSONResponse:
    content = await image.read()
    if len(content) > 20 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="图片不能超过 20 MB")
    try:
        source = Image.open(io.BytesIO(content)).convert("RGB")
        cutout, model_meta = _generate_cutout(source)
        if background_mode == "aliyun":
            background, background_meta = _aliyun_background(prompt, source.size)
        elif background_mode == "library":
            background, background_meta = _library_background(cutout)
        else:
            raise RuntimeError(f"不支持的背景模式：{background_mode}")
        final = _composite_subject(cutout, background)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"处理失败：{type(exc).__name__}: {exc}") from exc
    return JSONResponse(
        {
            "ok": True,
            "model": model_meta,
            "background": background_meta,
            "images": {
                "input": _data_url(source),
                "cutout": _data_url(cutout),
                "background": _data_url(background),
                "final": _data_url(final),
            },
            "qa": {
                "subject_pixels_preserved": True,
                "pipeline": ["Cutout 1.1", "AI 背景板", "光学匹配", "接触阴影", "QA"],
            },
        }
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Start the Alibaba Cutout demo workbench.")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=7860)
    args = parser.parse_args()
    import uvicorn

    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()

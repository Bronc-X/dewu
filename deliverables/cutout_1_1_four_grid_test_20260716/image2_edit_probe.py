from __future__ import annotations

import argparse
import base64
import json
import ssl
import urllib.request
from pathlib import Path
from urllib.error import HTTPError, URLError

import requests


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--mask", type=Path, required=True)
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--runtime", type=Path, default=Path(r"C:\Users\Administrator\.codex\skills\image-2\runtime.local.json"))
    parser.add_argument("--size", default="1024x1536")
    parser.add_argument("--quality", default="low")
    parser.add_argument("--timeout", type=int, default=240)
    return parser.parse_args()


def decode_item(item: dict[str, object]) -> bytes:
    b64 = item.get("b64_json")
    if isinstance(b64, str) and b64:
        return base64.b64decode(b64)
    url = item.get("url")
    if isinstance(url, str) and url:
        with urllib.request.urlopen(url, timeout=120, context=ssl.create_default_context()) as response:
            return response.read()
    raise RuntimeError("Image edit response has neither b64_json nor url.")


def main() -> None:
    args = parse_args()
    config = json.loads(args.runtime.read_text(encoding="utf-8"))
    base_url = str(config["url"]).rstrip("/")
    api_key = str(config["key"])
    endpoint = f"{base_url}/v1/images/edits"
    args.out.parent.mkdir(parents=True, exist_ok=True)

    data = {
        "model": "gpt-image-2",
        "prompt": args.prompt,
        "size": args.size,
        "quality": args.quality,
        "output_format": "png",
    }
    with args.input.open("rb") as input_handle, args.mask.open("rb") as mask_handle:
        files = {
            "image": (args.input.name, input_handle, "image/png"),
            "mask": (args.mask.name, mask_handle, "image/png"),
        }
        try:
            response = requests.post(
                endpoint,
                headers={"Authorization": f"Bearer {api_key}"},
                data=data,
                files=files,
                timeout=args.timeout,
            )
        except requests.RequestException as exc:
            raise RuntimeError(f"Image edit request failed: {exc}") from exc

    if response.status_code >= 400:
        detail = response.text[:1200].replace("\n", " ")
        raise RuntimeError(f"HTTP {response.status_code} from image edit endpoint: {detail}")
    result = response.json()
    items = result.get("data")
    if not isinstance(items, list) or not items:
        raise RuntimeError(f"Unexpected image edit response keys: {sorted(result.keys())}")
    args.out.write_bytes(decode_item(items[0]))
    print(
        {
            "ok": True,
            "endpoint": endpoint,
            "input": str(args.input),
            "mask": str(args.mask),
            "out": str(args.out.resolve()),
            "response_status": response.status_code,
        },
        flush=True,
    )


if __name__ == "__main__":
    main()

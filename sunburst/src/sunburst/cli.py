import base64
import json
import os
import time
from contextlib import closing
from importlib.resources import files
from pathlib import Path
from typing import Annotated, Literal

import httpx
import typer

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
MODEL = "gpt-image-2.6-sunburst"
PRICED_MODELS = {
    MODEL,
    "gpt-image-2.6-flare",
    "gpt-image-2.5-sunburst",
    "gpt-image-2.5-flare",
}
IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}

type Fields = dict[str, str | int]
type Upload = tuple[str, tuple[str, bytes, str]]
type Usage = dict[str, int | dict[str, int] | None]

app = typer.Typer(add_completion=False, no_args_is_help=True)


class RenderError(Exception):
    """A request failed without a usable image."""


def show_guide(value: bool) -> None:
    if value:
        typer.echo(
            files("sunburst").joinpath("prompting-guide.md").read_text(encoding="utf-8"), nl=False
        )
        raise typer.Exit()


def api_key() -> str:
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key:
        path = Path.home() / ".config/openai/api_key"
        if path.is_file():
            key = path.read_text(encoding="utf-8").strip()
    if not key:
        raise RenderError("set OPENAI_API_KEY or supply ~/.config/openai/api_key")
    return key


def read_image(response: httpx.Response) -> tuple[bytes, Usage | None]:
    if "text/event-stream" in response.headers.get("content-type", ""):
        for line in response.iter_lines():
            if not line.startswith("data:"):
                continue
            payload = line.removeprefix("data:").strip()
            if payload == "[DONE]":
                break
            event = json.loads(payload)
            kind = event.get("type", "")
            if kind == "error" or "error" in event:
                raise RenderError(f"OpenAI stopped: {event.get('error') or event}")
            if kind.endswith(".partial_image"):
                typer.echo("  partial image", err=True)
            elif kind.endswith(".completed"):
                return base64.b64decode(event["b64_json"], validate=True), event.get("usage")
    else:
        body = json.loads(response.read())
        if data := body.get("data"):
            return base64.b64decode(data[0]["b64_json"], validate=True), body.get("usage")
    raise RenderError("the response ended without a final image")


def render(
    client: httpx.Client, endpoint: str, fields: Fields, uploads: list[Upload]
) -> tuple[bytes, Usage | None, float, str | None]:
    data = {**fields, "stream": True, "partial_images": 1}
    for attempt in range(1, 5):
        request = client.build_request(
            "POST",
            f"images/{endpoint}",
            data=data if uploads else None,
            files=uploads or None,
            json=None if uploads else data,
        )
        started = time.monotonic()
        try:
            response = client.send(request, stream=True)
        except (httpx.ConnectError, httpx.ConnectTimeout) as error:
            if attempt == 4:
                raise RenderError("could not connect to OpenAI") from error
        except httpx.RequestError as error:
            raise RenderError(
                "connection failed after possible submission. Check usage before retrying"
            ) from error
        else:
            with closing(response):
                if response.is_success:
                    try:
                        image, usage = read_image(response)
                    except httpx.RequestError as error:
                        raise RenderError(
                            "image stream dropped. Check usage before retrying"
                        ) from error
                    except (KeyError, TypeError, ValueError) as error:
                        raise RenderError("OpenAI returned an invalid image response") from error
                    if not image.startswith(PNG_SIGNATURE):
                        raise RenderError("OpenAI did not return PNG bytes")
                    return (
                        image,
                        usage,
                        round(time.monotonic() - started, 1),
                        response.headers.get("x-request-id"),
                    )
                if response.status_code != 429 or attempt == 4:
                    try:
                        detail = response.read().decode(errors="replace")[:600]
                    except httpx.RequestError:
                        detail = "error body unavailable"
                    raise RenderError(f"OpenAI answered {response.status_code}: {detail}")
        time.sleep(2**attempt)
    raise AssertionError("request attempts exhausted")


def estimated_dollars(usage: Usage | None, model: str) -> float | None:
    if not usage or model not in PRICED_MODELS:
        return None
    given = usage.get("input_tokens_details")
    if not isinstance(given, dict):
        return None
    output_details = usage.get("output_tokens_details")
    output_tokens = output_details.get("image_tokens") if isinstance(output_details, dict) else None
    if output_tokens is None:
        output_tokens = usage.get("output_tokens")
    if isinstance(output_tokens, int):
        return (
            given.get("text_tokens", 0) * 5 + given.get("image_tokens", 0) * 8 + output_tokens * 30
        ) / 1_000_000
    return None


@app.command()
def main(
    guide: Annotated[
        bool,
        typer.Option(
            "--guide", callback=show_guide, is_eager=True, help="Print the prompting guide."
        ),
    ] = False,
    prompt: Annotated[str | None, typer.Option(help="Prompt text.")] = None,
    prompt_file: Annotated[
        Path | None, typer.Option(help="Read the prompt from a UTF-8 file.")
    ] = None,
    out: Annotated[
        Path | None, typer.Option(help="PNG path. Writes a .json receipt beside it.")
    ] = None,
    image: Annotated[
        list[Path] | None,
        typer.Option(help="Edit input or reference, in prompt order. Repeatable."),
    ] = None,
    model: Annotated[str, typer.Option(help="Image API model ID.")] = MODEL,
    size: Annotated[
        str, typer.Option(help="Output dimensions (WIDTHxHEIGHT or auto).")
    ] = "1536x1024",
    quality: Literal["low", "medium", "high", "xhigh", "max", "auto"] = "xhigh",
    complexity: Annotated[
        Literal["low", "medium", "high"] | None, typer.Option(help="Model planning effort.")
    ] = None,
    background: Literal["auto", "opaque", "transparent"] | None = None,
) -> None:
    """Generate or edit one PNG and save a JSON receipt."""
    if (prompt is None) == (prompt_file is None):
        raise typer.BadParameter("give exactly one of --prompt and --prompt-file")
    if out is None:
        raise typer.BadParameter("--out is required")
    receipt = out.with_suffix(".json")
    if receipt == out:
        raise typer.BadParameter("--out must differ from its .json receipt")
    images = image or []
    endpoint = "edits" if images else "generations"
    key = ""
    try:
        text = prompt_file.read_text(encoding="utf-8") if prompt_file else prompt
        if not text or not text.strip():
            raise typer.BadParameter("the prompt is empty")
        fields: Fields = {
            "model": model,
            "prompt": text,
            "size": size,
            "quality": quality,
            "n": 1,
            "output_format": "png",
        }
        if complexity is not None:
            fields["complexity"] = complexity
        if background is not None:
            fields["background"] = background
        uploads = []
        for path in images:
            media_type = IMAGE_TYPES.get(path.suffix.lower())
            if media_type is None:
                raise typer.BadParameter(f"{path}: use a PNG, JPEG, or WebP reference")
            uploads.append(("image[]", (path.name, path.read_bytes(), media_type)))
        base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
        out.parent.mkdir(parents=True, exist_ok=True)
        lock = receipt.with_suffix(".sunburst.lock")
        lock.touch(exist_ok=False)
        try:
            for path in (out, receipt):
                if path.exists() or path.is_symlink():
                    raise RenderError(f"{path} exists. Choose a new output name")
            key = api_key()
            with httpx.Client(
                base_url=base_url,
                headers={"Authorization": f"Bearer {key}"},
                timeout=httpx.Timeout(900, connect=300),
            ) as client:
                result, usage, seconds, request_id = render(client, endpoint, fields, uploads)
            cost = estimated_dollars(usage, model)
            record = {
                "endpoint": endpoint,
                **fields,
                "images": [str(path) for path in images],
                "usage": usage,
                "estimated_dollars": cost,
                "seconds": seconds,
                "request_id": request_id,
            }
            with out.open("xb") as output:
                output.write(result)
            with receipt.open("x", encoding="utf-8") as output:
                output.write(json.dumps(record, indent=1, ensure_ascii=False) + "\n")
        finally:
            lock.unlink()
    except (OSError, UnicodeError, RenderError, httpx.InvalidURL) as error:
        message = str(error)
        if key:
            message = message.replace(key, "[redacted]")
        typer.echo(f"sunburst: {message}", err=True)
        raise typer.Exit(1) from None

    price = "no cost estimate" if usage else "no usage"
    if cost is not None:
        price = f"about ${cost:.3f}"
    typer.echo(f"{out}  {seconds} s  {price}")

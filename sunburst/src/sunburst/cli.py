import base64
import json
import os
import re
import time
from contextlib import closing
from importlib.resources import files
from io import BytesIO
from pathlib import Path
from typing import Annotated, Literal

import httpx
import typer
from PIL import ExifTags, Image

MODEL = "gpt-image-2.6-sunburst"
SUNBURST_FLARE_MODELS = {
    MODEL,
    "gpt-image-2.6-flare",
    "gpt-image-2.5-sunburst",
    "gpt-image-2.5-flare",
}
MAX_EDGE = 3840
PIXEL_STEP = 16
MAX_ASPECT_RATIO = 3
MIN_PIXELS = 655_360
MAX_PIXELS = 8_294_400
IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}

IMAGE_READ_ERRORS = (Image.DecompressionBombError, OSError, SyntaxError, ValueError)
# The Images API accepts a base64 data URL of at most this many characters per input image.
MAX_IMAGE_URL = 20_971_520

type Fields = dict[str, str | int | dict[str, str | dict[str, str]]]
type Body = dict[str, object]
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


def validate_size(size: str, model: str) -> None:
    family = re.sub(r"-[0-9]{4}-[0-9]{2}-[0-9]{2}$", "", model)
    if size == "auto" or family not in SUNBURST_FLARE_MODELS:
        return
    match = re.fullmatch(r"([1-9][0-9]*)x([1-9][0-9]*)", size)
    if match is None:
        raise typer.BadParameter("use WIDTHxHEIGHT in pixels or auto", param_hint="--size")
    edges = match.groups()
    limit = f"each edge must be at most {MAX_EDGE:,} pixels"
    if max(map(len, edges)) > len(str(MAX_EDGE)):
        raise typer.BadParameter(limit, param_hint="--size")
    width, height = map(int, edges)
    if max(width, height) > MAX_EDGE:
        raise typer.BadParameter(limit, param_hint="--size")
    unaligned = [str(edge) for edge in (width, height) if edge % PIXEL_STEP]
    if unaligned:
        raise typer.BadParameter(
            f"edges must be multiples of {PIXEL_STEP} pixels. "
            f"Adjust {', '.join(unaligned)}. For 16:9, use 2048x1152",
            param_hint="--size",
        )
    if max(width, height) > MAX_ASPECT_RATIO * min(width, height):
        raise typer.BadParameter(
            f"aspect ratio must be between 1:{MAX_ASPECT_RATIO} and {MAX_ASPECT_RATIO}:1",
            param_hint="--size",
        )
    if not MIN_PIXELS <= width * height <= MAX_PIXELS:
        raise typer.BadParameter(
            f"image area must be between {MIN_PIXELS:,} and {MAX_PIXELS:,} pixels",
            param_hint="--size",
        )


def oriented_size(image: Image.Image) -> tuple[int, int]:
    width, height = image.size
    if image.getexif().get(ExifTags.Base.Orientation) in (5, 6, 7, 8):
        return height, width
    return width, height


def markup_upload(markup: Path, base_image: bytes) -> Upload:
    try:
        with Image.open(BytesIO(base_image)) as base:
            base_size = oriented_size(base)
    except IMAGE_READ_ERRORS as error:
        raise typer.BadParameter(
            "could not read the first --image", param_hint="--markup"
        ) from error

    data = markup.read_bytes()
    try:
        with Image.open(BytesIO(data), formats=["PNG"]) as overlay:
            width, height = base_size
            if oriented_size(overlay) != base_size:
                raise typer.BadParameter(
                    f"overlay must match the first --image after orientation ({width}x{height})",
                    param_hint="--markup",
                )
            if overlay.convert("RGBA").getchannel("A").getextrema() == (255, 255):
                raise typer.BadParameter("overlay must contain transparency", param_hint="--markup")
    except IMAGE_READ_ERRORS as error:
        raise typer.BadParameter("could not read a PNG overlay", param_hint="--markup") from error
    return "markup", (markup.name, data, "image/png")


def png_dimensions(data: bytes) -> tuple[int, int]:
    try:
        with Image.open(BytesIO(data), formats=["PNG"]) as image:
            dimensions = image.size
            image.verify()
    except IMAGE_READ_ERRORS as error:
        raise RenderError("OpenAI did not return a valid PNG") from error
    return dimensions


def svg_text(data: bytes) -> str:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise RenderError("OpenAI did not return SVG text") from error
    if re.search(r"<svg[\s>]", text) is None:
        raise RenderError("OpenAI did not return an SVG document")
    return text


def image_reference(path: Path, data: bytes, media_type: str) -> dict[str, str]:
    url = f"data:{media_type};base64,{base64.b64encode(data).decode()}"
    if len(url) > MAX_IMAGE_URL:
        raise typer.BadParameter(f"{path}: too large to send as an SVG reference")
    return {"image_url": url}


def api_key() -> str:
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key:
        path = Path.home() / ".config/openai/api_key"
        if path.is_file():
            key = path.read_text(encoding="utf-8").strip()
    if not key:
        raise RenderError("set OPENAI_API_KEY or supply ~/.config/openai/api_key")
    return key


def read_image(response: httpx.Response) -> tuple[bytes, Usage | None, Usage | None]:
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
                return (
                    base64.b64decode(event["b64_json"], validate=True),
                    event.get("usage"),
                    None,
                )
    else:
        body = json.loads(response.read())
        if data := body.get("data"):
            return (
                base64.b64decode(data[0]["b64_json"], validate=True),
                body.get("usage"),
                body.get("svg_usage"),
            )
    raise RenderError("the response ended without a final image")


def render(
    client: httpx.Client, endpoint: str, data: Body, uploads: list[Upload]
) -> tuple[bytes, Usage | None, Usage | None, float, str | None]:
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
                        image, usage, svg_usage = read_image(response)
                    except httpx.RequestError as error:
                        raise RenderError(
                            "image stream dropped. Check usage before retrying"
                        ) from error
                    except (KeyError, TypeError, ValueError) as error:
                        raise RenderError("OpenAI returned an invalid image response") from error
                    return (
                        image,
                        usage,
                        svg_usage,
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
    if not usage or model not in SUNBURST_FLARE_MODELS:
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
        Path | None,
        typer.Option(help="PNG path, or .svg for vector output. Writes a .json receipt beside it."),
    ] = None,
    image: Annotated[
        list[Path] | None,
        typer.Option(help="Edit input or reference, in prompt order. Repeatable."),
    ] = None,
    markup: Annotated[
        Path | None, typer.Option(help="Transparent PNG overlay matching the first edit image.")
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
    svg_model: Annotated[
        str | None,
        typer.Option(help="SVG author model, for projects with SVG model selection."),
    ] = None,
    svg_effort: Annotated[
        Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"] | None,
        typer.Option(help="SVG author reasoning effort."),
    ] = None,
) -> None:
    """Generate or edit one PNG or SVG and save a JSON receipt."""
    if (prompt is None) == (prompt_file is None):
        raise typer.BadParameter("give exactly one of --prompt and --prompt-file")
    if out is None:
        raise typer.BadParameter("--out is required")
    receipt = out.with_suffix(".json")
    if receipt == out:
        raise typer.BadParameter("--out must differ from its .json receipt")
    images = image or []
    if markup is not None and not images:
        raise typer.BadParameter(
            "requires a base image supplied with --image", param_hint="--markup"
        )
    svg = out.suffix.lower() == ".svg"
    if not svg and (svg_model is not None or svg_effort is not None):
        raise typer.BadParameter("needs an --out path ending in .svg", param_hint="--svg-*")
    if svg and markup is not None:
        raise typer.BadParameter("not supported with SVG output", param_hint="--markup")
    if svg and background == "transparent":
        raise typer.BadParameter(
            "a transparent background needs PNG output", param_hint="--background"
        )
    validate_size(size, model)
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
            "output_format": "svg" if svg else "png",
        }
        author: dict[str, str | dict[str, str]] = {}
        if svg_model is not None:
            author["model"] = svg_model
        if svg_effort is not None:
            author["reasoning"] = {"effort": svg_effort}
        if author:
            fields["svg"] = author
        if complexity is not None:
            fields["complexity"] = complexity
        if background is not None:
            fields["background"] = background
        uploads: list[Upload] = []
        references = []
        for path in images:
            media_type = IMAGE_TYPES.get(path.suffix.lower())
            if media_type is None:
                raise typer.BadParameter(f"{path}: use a PNG, JPEG, or WebP reference")
            if svg:
                references.append(image_reference(path, path.read_bytes(), media_type))
            else:
                uploads.append(("image[]", (path.name, path.read_bytes(), media_type)))
        # SVG output cannot stream, and its nested options need a JSON body.
        body: Body = (
            {**fields, **({"images": references} if references else {})}
            if svg
            else {**fields, "stream": True, "partial_images": 1}
        )
        if markup is not None:
            _, (_, base_image, _) = uploads[0]
            uploads.append(markup_upload(markup, base_image))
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
                result, usage, svg_usage, seconds, request_id = render(
                    client, endpoint, body, uploads
                )
            if svg:
                svg_text(result)
                measured: dict[str, object] = {"svg_usage": svg_usage}
            else:
                output_width, output_height = png_dimensions(result)
                measured = {"output_width": output_width, "output_height": output_height}
            cost = estimated_dollars(usage, model)
            record = {
                "endpoint": endpoint,
                **fields,
                "images": [str(path) for path in images],
                **measured,
                "usage": usage,
                "estimated_dollars": cost,
                "seconds": seconds,
                "request_id": request_id,
            }
            if markup is not None:
                record["markup"] = str(markup)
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
        if svg:
            price += " plus SVG authoring"
    typer.echo(f"{out}  {seconds} s  {price}")

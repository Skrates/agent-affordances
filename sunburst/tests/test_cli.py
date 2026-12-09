import base64
import json
from collections.abc import Callable, Iterator
from io import BytesIO
from pathlib import Path

import httpx
import pytest
from PIL import ExifTags, Image
from typer.testing import CliRunner

from sunburst import cli

type RequestHandler = Callable[[httpx.Request], httpx.Response]
type MockHTTP = Callable[[RequestHandler], None]


def png(size: tuple[int, int], alpha: int = 255) -> bytes:
    with Image.new("RGBA", size, (255, 0, 0, alpha)) as image, BytesIO() as buffer:
        image.save(buffer, format="PNG")
        return buffer.getvalue()


PNG = png((3, 2))
IMAGE = base64.b64encode(PNG).decode()
USAGE = {
    "input_tokens_details": {"text_tokens": 100, "image_tokens": 50},
    "output_tokens": 400,
}


@pytest.fixture(autouse=True)
def mock_http(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> MockHTTP:
    monkeypatch.setenv("OPENAI_API_KEY", "example-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://images.example.test/v1")
    monkeypatch.setenv("HOME", str(tmp_path))
    client = httpx.Client

    def install(handler: RequestHandler) -> None:
        def make_client(
            *, base_url: str, headers: dict[str, str], timeout: httpx.Timeout
        ) -> httpx.Client:
            return client(
                base_url=base_url,
                headers=headers,
                timeout=timeout,
                transport=httpx.MockTransport(handler),
            )

        monkeypatch.setattr(cli.httpx, "Client", make_client)

    def unexpected(request: httpx.Request) -> httpx.Response:
        pytest.fail(f"unexpected HTTP request {request.url}")

    install(unexpected)
    return install


def test_guide_works_without_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY")
    result = CliRunner().invoke(cli.app, ["--guide"])
    assert result.exit_code == 0, result.output
    assert "Prime Studios Sunburst prompting guide" in result.stdout
    assert "Image 1 is the base plate" in result.stdout
    assert result.stderr == ""


def test_generation_json_and_receipt(tmp_path: Path, mock_http: MockHTTP) -> None:
    def generate(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/images/generations"
        assert request.headers["authorization"] == "Bearer example-key"
        assert json.loads(request.content) == {
            "model": "gpt-image-2.6-sunburst",
            "prompt": "Keep the prompt intact.  ",
            "size": "1536x1024",
            "quality": "xhigh",
            "n": 1,
            "output_format": "png",
            "stream": True,
            "partial_images": 1,
            "background": "transparent",
            "complexity": "low",
        }
        return httpx.Response(
            200,
            json={"data": [{"b64_json": IMAGE}], "usage": USAGE},
            headers={"x-request-id": "r1"},
        )

    mock_http(generate)
    out = tmp_path / "frames" / "plate.png"
    result = CliRunner().invoke(
        cli.app,
        [
            "--prompt",
            "Keep the prompt intact.  ",
            "--out",
            str(out),
            "--background",
            "transparent",
            "--complexity",
            "low",
        ],
    )
    assert result.exit_code == 0, result.output
    assert result.stdout.startswith(f"{out}  ")
    assert result.stderr == ""
    assert out.read_bytes() == PNG
    receipt = json.loads(out.with_suffix(".json").read_text())
    assert receipt["endpoint"] == "generations"
    assert receipt["quality"] == "xhigh"
    assert receipt["size"] == "1536x1024"
    assert (receipt["output_width"], receipt["output_height"]) == (3, 2)
    assert receipt["request_id"] == "r1"
    assert receipt["usage"] == USAGE
    assert receipt["estimated_dollars"] == pytest.approx(0.0129)
    assert receipt["prompt"] == "Keep the prompt intact.  "
    assert receipt["background"] == "transparent"
    assert receipt["complexity"] == "low"
    assert "stream" not in receipt


def test_edit_sends_ordered_references_and_reads_final_stream_event(
    tmp_path: Path, mock_http: MockHTTP
) -> None:
    def edit(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/images/edits"
        assert request.headers["content-type"].startswith("multipart/form-data;")
        form = request.content
        assert b'filename="base.PNG"\r\nContent-Type: image/png' in form
        assert b'filename="detail.webp"\r\nContent-Type: image/webp' in form
        assert form.index(b'filename="base.PNG"') < form.index(b'filename="detail.webp"')
        assert b'name="prompt"\r\n\r\nUse image 2 for the detail.\n\r\n' in form
        assert b'name="stream"\r\n\r\ntrue\r\n' in form
        assert b'name="size"\r\n\r\n2048x1152\r\n' in form
        assert b'name="quality"\r\n\r\nhigh\r\n' in form
        frames = (
            'data: {"type":"image_edit.partial_image","b64_json":"unused"}\n\n'
            f"data: {json.dumps({'type': 'image_edit.completed', 'b64_json': IMAGE})}\n\n"
        )
        return httpx.Response(200, text=frames, headers={"content-type": "text/event-stream"})

    mock_http(edit)
    base, detail = tmp_path / "base.PNG", tmp_path / "detail.webp"
    base.write_bytes(PNG)
    detail.write_bytes(b"reference")
    brief = tmp_path / "edit.txt"
    brief.write_text("Use image 2 for the detail.\n")
    out = tmp_path / "edit.png"
    result = CliRunner().invoke(
        cli.app,
        [
            "--prompt-file",
            str(brief),
            "--out",
            str(out),
            "--image",
            str(base),
            "--image",
            str(detail),
            "--size",
            "2048x1152",
            "--quality",
            "high",
        ],
    )
    assert result.exit_code == 0, result.output
    assert result.stderr == "  partial image\n"
    assert out.read_bytes() == PNG
    receipt = json.loads(out.with_suffix(".json").read_text())
    assert receipt["images"] == [str(base), str(detail)]
    assert receipt["endpoint"] == "edits"


@pytest.mark.parametrize("existing", [".png", ".json", ".sunburst.lock"])
def test_existing_output_receipt_or_lock_blocks_render(tmp_path: Path, existing: str) -> None:
    occupied = tmp_path / f"plate{existing}"
    occupied.write_text("keep")
    result = CliRunner().invoke(
        cli.app, ["--prompt", "A frame", "--out", str(tmp_path / "plate.png")]
    )
    assert result.exit_code == 1, result.output
    assert occupied.read_text() == "keep"


class DroppedStream(httpx.SyncByteStream):
    def __iter__(self) -> Iterator[bytes]:
        yield b'data: {"type":"image_generation.partial_image"}\n\n'
        raise httpx.ReadError("lost response")


@pytest.mark.parametrize("failure", ["response dropped", "timeout", "500", "partial only"])
def test_uncertain_submission_never_resends(
    tmp_path: Path,
    mock_http: MockHTTP,
    failure: str,
) -> None:
    calls = 0

    def fails(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if failure == "response dropped":
            return httpx.Response(
                200, stream=DroppedStream(), headers={"content-type": "text/event-stream"}
            )
        if failure == "timeout":
            raise httpx.ReadTimeout("did not get headers")
        if failure == "partial only":
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                text='data: {"type":"image_generation.partial_image"}\n\ndata: [DONE]\n\n',
            )
        return httpx.Response(500, text="failure")

    mock_http(fails)
    result = CliRunner().invoke(
        cli.app, ["--prompt", "A frame", "--out", str(tmp_path / "plate.png")]
    )
    assert result.exit_code == 1, result.output
    assert calls == 1
    assert list(tmp_path.iterdir()) == []


def test_retries_connection_failure_and_rate_limit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    mock_http: MockHTTP,
) -> None:
    calls = 0

    def transient_failure(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("could not connect")
        if calls == 2:
            return httpx.Response(429)
        return httpx.Response(200, json={"data": [{"b64_json": IMAGE}]})

    monkeypatch.setattr(cli.time, "sleep", lambda _: None)
    mock_http(transient_failure)
    result = CliRunner().invoke(
        cli.app, ["--prompt", "A frame", "--out", str(tmp_path / "plate.png")]
    )
    assert result.exit_code == 0, result.output
    assert calls == 3


@pytest.mark.parametrize("payload", [b"", b"another file type", PNG[:24]])
def test_invalid_png_reply_writes_no_artifacts(
    tmp_path: Path, mock_http: MockHTTP, payload: bytes
) -> None:
    def malformed_image(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"data": [{"b64_json": base64.b64encode(payload).decode()}]}
        )

    mock_http(malformed_image)
    result = CliRunner().invoke(
        cli.app, ["--prompt", "A frame", "--out", str(tmp_path / "plate.png")]
    )
    assert result.exit_code == 1, result.output
    assert "did not return a valid PNG" in result.stderr
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("size", "message"),
    [
        ("1920\u00d71080", "use WIDTHxHEIGHT"),
        ("1920x1080", "multiples of 16"),
        ("3856x2160", "at most 3,840 pixels"),
        ("2048x512", "aspect ratio"),
        ("512x512", "image area"),
        ("3840x3840", "image area"),
    ],
)
def test_invalid_size_fails_before_request(tmp_path: Path, size: str, message: str) -> None:
    out = tmp_path / "new" / "result.png"
    run = CliRunner().invoke(
        cli.app,
        [
            "--prompt",
            "A frame",
            "--out",
            str(out),
            "--size",
            size,
            "--model",
            "gpt-image-2.5-flare-2026-09-08",
        ],
    )
    assert run.exit_code == 2, run.output
    assert message in run.stderr
    assert not out.parent.exists()


@pytest.mark.parametrize("rotated", [None, "base", "overlay"])
def test_markup_multipart_and_auto_size_receipt(
    tmp_path: Path, mock_http: MockHTTP, rotated: str | None
) -> None:
    base, reference, overlay = (tmp_path / name for name in ("base.jpg", "ref.png", "marks.png"))
    with Image.new("RGB", (2, 3) if rotated == "base" else (3, 2)) as image:
        orientation = image.getexif()
        orientation[ExifTags.Base.Orientation] = 6 if rotated == "base" else 1
        image.save(base, exif=orientation)
    reference.write_bytes(png((5, 4)))
    with Image.new("RGBA", (2, 3) if rotated == "overlay" else (3, 2)) as marks:
        marks.putpixel((1, 1), (255, 0, 0, 255))
        orientation = marks.getexif()
        orientation[ExifTags.Base.Orientation] = 6 if rotated == "overlay" else 1
        marks.save(overlay, exif=orientation)
    overlay_bytes = overlay.read_bytes()

    def edit(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/images/edits"
        form = request.content
        assert form.index(b'filename="base.jpg"') < form.index(b'filename="ref.png"')
        assert base.read_bytes() in form
        assert (
            b'name="markup"; filename="marks.png"\r\nContent-Type: image/png\r\n\r\n'
            + overlay_bytes
        ) in form
        assert b'name="size"\r\n\r\nauto\r\n' in form
        return httpx.Response(200, json={"data": [{"b64_json": IMAGE}]})

    mock_http(edit)
    out = tmp_path / "result.png"
    run = CliRunner().invoke(
        cli.app,
        [
            "--prompt",
            "Replace the marked prop.",
            "--out",
            str(out),
            "--size",
            "auto",
            "--image",
            str(base),
            "--image",
            str(reference),
            "--markup",
            str(overlay),
        ],
    )
    assert run.exit_code == 0, run.output
    receipt = json.loads(out.with_suffix(".json").read_text())
    assert receipt["images"] == [str(base), str(reference)]
    assert receipt["markup"] == str(overlay)
    assert receipt["size"] == "auto"
    assert (receipt["output_width"], receipt["output_height"]) == (3, 2)


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        (png((5, 4), alpha=0), "overlay must match"),
        (PNG, "must contain transparency"),
        (b"not a PNG", "could not read a PNG overlay"),
    ],
)
def test_invalid_markup_fails_before_request(tmp_path: Path, payload: bytes, message: str) -> None:
    base, overlay = tmp_path / "base.png", tmp_path / "marks.png"
    base.write_bytes(PNG)
    overlay.write_bytes(payload)
    out = tmp_path / "new" / "result.png"
    run = CliRunner().invoke(
        cli.app,
        [
            "--prompt",
            "Replace the marked prop.",
            "--image",
            str(base),
            "--markup",
            str(overlay),
            "--out",
            str(out),
        ],
    )
    assert run.exit_code == 2, run.output
    assert message in run.stderr
    assert not out.parent.exists()


def test_markup_requires_base_image(tmp_path: Path) -> None:
    run = CliRunner().invoke(
        cli.app,
        [
            "--prompt",
            "A frame",
            "--out",
            str(tmp_path / "result.png"),
            "--markup",
            str(tmp_path / "marks.png"),
        ],
    )
    assert run.exit_code == 2, run.output
    assert "requires a base image" in run.stderr
    assert list(tmp_path.iterdir()) == []


SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 8 8"><rect width="8" height="8"/></svg>'
)
SVG_USAGE = {"input_tokens": 9, "output_tokens": 70, "total_tokens": 79, "model": "author"}


def test_svg_out_sends_one_unstreamed_json_request_with_references(
    tmp_path: Path, mock_http: MockHTTP
) -> None:
    reference = tmp_path / "reference.jpg"
    reference.write_bytes(b"jpeg bytes")

    def edit(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/images/edits"
        assert json.loads(request.content) == {
            "model": "gpt-image-2.6-sunburst",
            "prompt": "Redraw image 1 as a flat icon.",
            "size": "1024x1024",
            "quality": "xhigh",
            "n": 1,
            "output_format": "svg",
            "svg": {"reasoning": {"effort": "high"}},
            "images": [
                {"image_url": "data:image/jpeg;base64," + base64.b64encode(b"jpeg bytes").decode()}
            ],
        }
        return httpx.Response(
            200,
            json={
                "data": [{"b64_json": base64.b64encode(SVG).decode()}],
                "usage": USAGE,
                "svg_usage": SVG_USAGE,
            },
        )

    mock_http(edit)
    out = tmp_path / "icon.SVG"
    result = CliRunner().invoke(
        cli.app,
        [
            "--prompt",
            "Redraw image 1 as a flat icon.",
            "--image",
            str(reference),
            "--size",
            "1024x1024",
            "--svg-effort",
            "high",
            "--out",
            str(out),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "plus SVG authoring" in result.stdout
    assert out.read_bytes() == SVG
    receipt = json.loads(out.with_suffix(".json").read_text())
    assert receipt["output_format"] == "svg"
    assert receipt["svg_usage"] == SVG_USAGE
    assert receipt["images"] == [str(reference)]
    assert "output_width" not in receipt


@pytest.mark.parametrize("payload", [b"\xff\xfe\x00", PNG, b"<html></html>"])
def test_reply_that_is_not_svg_writes_no_artifacts(
    tmp_path: Path, mock_http: MockHTTP, payload: bytes
) -> None:
    mock_http(
        lambda request: httpx.Response(
            200, json={"data": [{"b64_json": base64.b64encode(payload).decode()}]}
        )
    )
    out = tmp_path / "icon.svg"
    result = CliRunner().invoke(cli.app, ["--prompt", "An icon", "--out", str(out)])
    assert result.exit_code == 1, result.output
    assert "did not return" in result.stderr
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("arguments", "out_name", "message"),
    [
        (["--background", "transparent"], "icon.svg", "needs PNG output"),
        (["--svg-effort", "low"], "icon.png", "needs an --out path ending in .svg"),
        (["--svg-model", "author"], "icon.png", "needs an --out path ending in .svg"),
    ],
)
def test_svg_options_that_cannot_apply_fail_before_request(
    tmp_path: Path, arguments: list[str], out_name: str, message: str
) -> None:
    result = CliRunner().invoke(
        cli.app, ["--prompt", "An icon", "--out", str(tmp_path / out_name), *arguments]
    )
    assert result.exit_code == 2, result.output
    assert message in result.stderr
    assert list(tmp_path.iterdir()) == []


def test_svg_output_refuses_markup(tmp_path: Path) -> None:
    base = tmp_path / "base.png"
    base.write_bytes(PNG)
    overlay = tmp_path / "marks.png"
    overlay.write_bytes(png((3, 2), alpha=0))
    result = CliRunner().invoke(
        cli.app,
        [
            "--prompt",
            "An icon",
            "--image",
            str(base),
            "--markup",
            str(overlay),
            "--out",
            str(tmp_path / "icon.svg"),
        ],
    )
    assert result.exit_code == 2, result.output
    assert "not supported with SVG output" in result.stderr

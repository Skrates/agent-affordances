import base64
import json
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from sunburst import cli

type RequestHandler = Callable[[httpx.Request], httpx.Response]
type MockHTTP = Callable[[RequestHandler], None]

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jP2sAAAAASUVORK5CYII="
)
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


@pytest.mark.parametrize("payload", [b"", b"another file type"])
def test_empty_or_non_png_reply_writes_no_artifacts(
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
    assert "did not return PNG bytes" in result.stderr
    assert list(tmp_path.iterdir()) == []

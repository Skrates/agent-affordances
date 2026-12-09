# sunburst

Generate or edit one PNG or SVG with GPT Image, then save it with a JSON receipt. The
default is `gpt-image-2.6-sunburst`, `xhigh` quality, at `1536x1024`.

## Install

From the repository root, run `uv tool install ./sunburst` to install the
command. If the standalone script already occupies `~/.local/bin/sunburst`,
run `uv run --project sunburst sunburst --guide` from the checkout to use the
packaged CLI alongside it. Move the standalone script aside before installing
the package under the same command name.

The command reads `OPENAI_API_KEY`, then `~/.config/openai/api_key` if the variable
is unset or empty. `OPENAI_BASE_URL` defaults to `https://api.openai.com/v1`.

## Use

Set `--size WIDTHxHEIGHT` in pixels, or use `--size auto` to let the model choose.
For GPT Image 2.5 and 2.6 Sunburst and Flare, including dated snapshots, the CLI checks the
[model's size limits](https://developers.openai.com/api/docs/guides/image-generation#size-and-quality-options)
locally. Use `2048x1152` for a 16:9 image.

```sh
sunburst --guide
sunburst --prompt-file brief.txt --size 1536x864 --out shots/plate.png
sunburst --prompt-file edit.txt --image shots/plate.png --image prop.webp \
  --complexity low --out shots/plate-edit.png
sunburst --prompt-file edit.txt --image shots/plate.png --markup overlay.png \
  --out shots/plate-markup-edit.png
sunburst --prompt "Centered brass key, full silhouette and clear margins" \
  --background transparent --size 1024x1024 --out props/key.png
sunburst --prompt-file icon.txt --image reference.jpg --size 1024x1024 \
  --out icons/app.svg
```

Run `sunburst --guide` before writing the prompt. It prints the bundled
[Prime Studios prompting guide](src/sunburst/prompting-guide.md) without an API
call. Paste the resulting prompt into `--prompt` or save it for `--prompt-file`.
The command sends the prompt as written. With repeated `--image` flags, put
the base frame first and name the references by number in the prompt.

Add `--markup overlay.png` to guide a targeted edit on a supported model
such as GPT Image 2.6 Sunburst or Flare. Draw the annotation on a transparent
PNG that matches the displayed dimensions of the first `--image` after EXIF
orientation. In the prompt, name the intended change and which details to
preserve.

Give `--out` a path ending in `.svg` for
[SVG output](https://developers.openai.com/api/docs/guides/image-generation#generate-svg-output).
The image model draws a reference picture, which `--size`, `--quality` and
`--complexity` control, and an author model writes the SVG from it. The request
needs a model and project with SVG access. It is sent as JSON without
streaming, so there is no progress line, and `--image` references travel
inside it as data URLs. `--markup` and `--background transparent` are refused.
`--svg-model` names the author model, for example a current GPT model the
project can use. A project with SVG model selection must pass it: without it
the API answers 400 and names `svg.model`. `--svg-effort` sets the author's
reasoning effort. The receipt records
`svg_usage` in place of pixel dimensions, and the cost estimate covers the
reference picture only.

Progress and failures go to stderr. On success, stdout shows the PNG path,
elapsed time, and estimated cost. The adjacent JSON receipt records the
submitted prompt, model settings, ordered input paths, API usage, estimated
dollars, elapsed seconds, and request ID. The receipt preserves the requested
`size` and records the PNG's actual pixel dimensions in `output_width` and
`output_height`. It also records the `markup` path when supplied. Estimates use
[standard GPT Image list prices](https://developers.openai.com/api/docs/pricing#image-generation)
for Sunburst and Flare when usage is available.

Each run expects a fresh image and receipt path. A concurrent invocation for the
same output stem fails before sending. A killed process can leave a
`<stem>.sunburst.lock` file, which can be removed after the original process
has exited.

The request streams. The CLI retries connection establishment failures and HTTP
429 responses. After a timeout or stream failure with uncertain delivery, check
the provider's usage before submitting again.

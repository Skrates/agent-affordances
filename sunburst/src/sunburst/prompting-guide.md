# Prime Studios Sunburst prompting guide

## Generate a frame

Name the deliverable and its use, whether it is a keyframe, clean plate,
character reference, diagram, or mockup. Describe the subject and action, what sits where in frame,
camera angle and crop, and the visible light, surfaces, and palette. Name hard
requirements such as visible hands, room at the edge for a title, or a fixed
background. For an exact phrase, quote it and specify its placement, type
treatment, and occurrence count.

A short prompt is enough for a simple frame. For a complex composition, use
sections for the scene, subject, framing, and constraints.

> Create a clean 16:9 set plate for a prop insert. From table height, frame a
> weathered brass key in the lower-right third of an oak tabletop. Soft morning
> light enters from camera left. Leave the upper-left two-thirds open for a
> title added in post. Keep the whole key in frame, with no people or lettering.

## Edit a frame

Put the frame to edit first. Number the supplied images in the same order as
the repeated `--image` flags and assign each a purpose, such as base frame,
identity, costume, lighting, or set. State what to change, where it goes, and
which features to preserve. For likeness or product consistency, name the
features and proportions that must survive the edit. Return to an approved
reference if iterative edits start to drift.

> Image 1 is the base plate. Image 2 is the reference for the key. Replace
> the key on the lower-right corner of the table with the key from Image 2.
> Preserve the camera angle, crop, tabletop grain, daylight direction, and the
> empty title area. Match the replacement key's contact shadow to the plate.

For a precise local edit, identify the region using a visible landmark or
circle it on a transparent PNG overlay. Pass the overlay with `--markup` at
the same displayed dimensions as the first `--image`. Describe the change
inside the circle and ask for the circle to be absent in the result. If surrounding
pixels must match exactly, composite the approved region over the original.

## Choose settings and review

- Use Sunburst for complex layouts, fine detail, and precise edits. Use Flare
  for fast exploration. Compare them with the same prompt, inputs, size, and
  quality setting.
- Use `--size 1536x864` for a 16:9 frame. Set the size in the command and describe
  framing in the prompt.
- Use `--complexity` to control planning effort and `--quality` to control
  rendered detail. Try low complexity for one tightly specified edit. Change
  one setting at a time when comparing results.
- Use `--background transparent` for cutouts and verify the PNG's alpha channel.
- Inspect the result for composition, exact wording, likeness, and preserved
  details. For the next pass, feed the selected output back as an edit, ask
  for one change, and repeat the preservation requirements that matter.

Adapted from the GPT Image 2.6 guide in Prime Studios at
`skills/Sunburst-Flare-prompting/prompting-guide.md`. See the
[full OpenAI guide](https://developers.openai.com/api/docs/guides/image-prompting)
for illustrated examples.

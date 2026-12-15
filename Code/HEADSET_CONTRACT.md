# Headset contract: the lab resources zip (#105)

What a lab resources zip carries and how the headset loads it. Narration (#92,
`Code/Narration/`) and provisioning (#103, `Code/Provisioning/`) both write into
the same zip; the headset importer (Quest3_CyberAR#39) reads it.
`Code/Narration/bundle.py validate` checks every rule here that can be checked from
the files; the rules it can't check are marked *(headset)*.

**Status: settled on paper, not yet seen on a headset** (2026-12-15). The importer
is Quest3_CyberAR#40 (compiled; not yet run on a device). This file follows its rules
(`reference/lab-format/object-sources.md` there), with one change the headset takes
from here: the lab's `color` on a provided model paints only materials named `tint`.
That change is one commit on top of Quest3_CyberAR#40, on the headset branch
`claude/vibrant-brown-lbjvh3`, and is not compiled yet. "Checked against the headset"
below cites that branch. This file and `bundle.py` change together.

## Layout

```
<Name>Lab.zip
  <Name>Lab/                   the zip's own name (the headset opens this folder)
    Audios/<audioClip>.wav     narration, one per clip (NARRATION.md, "Resources zip")
    Models/<prefab>.glb        provided models; only when the lab has any
    Textures/<texture>.jpg     every texture the lab names
    Videos/
    CREDITS.txt                credits for CC-BY assets; only when there are any
    <Lab_Name>.json            the lab, json_lab v2.0
```

- Every folder is flat. File names use only letters, digits, `_` and `-`, and are
  matched **exactly, case included** (the headset's filesystem is case-sensitive).
  Extensions are lowercase: `.wav`, `.glb`, `.jpg`.
- The credits file is not `.json`, because the headset opens the first `.json` it
  finds in the folder.
- The lab JSON is the bundled **copy**; the original lab file is never edited.
  Narration and provisioning can write into the same bundle in either order.

## How a lab names a model

A `SceneObject.prefab` value is looked up in this order *(headset)*:

1. **`Models/<prefab>.glb`** in the bundle: a provided model (rules below).
2. **A built-in shape**: the headset builds it itself; no file is shipped. A bundle
   writes the name exactly as below (`validate` insists); the headset matches it
   ignoring case.

   | Name | Shape at scale 1 |
   |---|---|
   | `spherePrimitive` | sphere, 1 m across; an equirectangular map wraps like a planet |
   | `cubePrimitive` | 1 m cube |
   | `planePrimitive` | flat square, 1 m x 1 m, facing +Y, one-sided |
   | `quadPrimitive` | flat square, 1 m x 1 m, facing -Z, one-sided |
   | `cylinderPrimitive` | 1 m across, 1 m tall |
   | `capsulePrimitive` | 0.5 m across, 1 m tall |
   | `arrowPrimitive` | points +Z, 1 m long; shaft 0.08 m, head 0.2 m across |
   | `conePrimitive` | base 1 m across, 1 m tall, apex +Y |
   | `torusPrimitive` | ring around Y, 1 m across, tube 0.2 m thick |
   | `domePrimitive` | half sphere, 1 m across, 0.5 m tall, flat base down |
   | `gridPrimitive` | 10 x 10 grid of lines, 1 m x 1 m, flat, seen from both sides |
   | `panelPrimitive` | rounded board, 1 m x 1 m, 2 cm thick, front facing -Z |

   Every shape fits a 1 m cube at scale 1, centered, the same rule as provided
   models. Each has a collider and one material, which takes `color` and `texture`.
3. **A built-in prefab** from `Resources/Prefabs/<prefab>` (networked:
   `Resources/Networked/Prefabs/<prefab>Networked`). `validate` compares these
   ignoring case; the headset's documentation says it matches them exactly, so a
   bundle should write the app's own spelling: `SunPrefab`, `moveableSphere`, `clickableSphere`,
   `tinySphere`, `textPrefab`, `robotIdle` (and `demoPrefab`, the module's own
   object). The app also has `demoButtonPrefab`, its own nav button, which it adds
   to every module itself; a lab shouldn't name it (`validate` warns).
4. Otherwise a **placeholder**: a gray 1 m cube with the object's position, scale,
   components and children, and an error in the log naming the prefab. The object
   is never skipped, so clip changes and components that refer to it still work. A
   `Models/` file that fails to load falls through to steps 2-4. The placeholder
   takes the lab's `color` like a shape does, so a colored one is not gray.

A model in `Models/` wins over a shape of the same name, and a shape over a built-in
prefab. The headset matches a `Models/` file's name ignoring case; a bundle still
writes it exactly.

### What this means for the simple shapes (#109) *(decided 2026-12-15)*

The headset builds the shapes #109 planned to ship as models, so provisioning names
the headset's shape instead of building and bundling a file. One exception: the ring.

| #109 shape | In the bundled lab | Note |
|---|---|---|
| `sphere`, `cube`, `plane`, `capsule`, `cylinder`, `quad` | `<shape>Primitive` | the cylinder is 1 m across, not Unity's 0.5 |
| `arrow` | `arrowPrimitive` | points **+Z** (a #109 model pointed +Y); shaft 0.08, head 0.2 across |
| `cone` | `conePrimitive` | same shape |
| `dome` | `domePrimitive` | same shape |
| `grid` | `gridPrimitive` | 10 x 10 cells, 1 cm lines |
| `rounded_panel` | `panelPrimitive` | **0.02** thick (a #109 model was 0.04), so its front face is at z = -0.01 before the lab's scale; text goes just in front of that |
| `ring` (a thin orbit ring) | **still a provided model** | the headset's `torusPrimitive` has a tube 0.2 m thick at scale 1. Scaling can't thin a tube, so it can't draw an orbit line |
| (new) `torus` | `torusPrimitive` | a thick ring or donut, if a lab needs one |

So `shapes.HEADSET_PRIMITIVES` (which `routing.HEADSET_PRIMITIVES` and `reuse.SHAPES`
follow) holds the twelve shapes with a `Primitive` name above (#109 calls the board
`panel`), and the only shape still built and seeded as a model is the thin ring
(`ringShape`, one `tint` material). `shapes.PRIMITIVE_PREFABS` is kept equal to
`bundle.PRIMITIVES` by the provisioning smoke test.

`validate` lists a `prefab` that is none of 1–3 as **missing** (as it does a
primitive name in the wrong case), and a model file no object uses as a warning.

## Provided models (`Models/<prefab>.glb`)

- **GLB**: glTF 2.0 binary, one self-contained file. No external files; images
  embedded as PNG or JPEG. Loaded with glTFast *(headset)*.
- **No extension the headset can't read without extra packages**: a GLB may require
  only `KHR_materials_unlit`, `KHR_texture_transform` and `KHR_mesh_quantization`.
  Draco, meshopt and KTX2/Basis compression are refused.
- **Orientation and size:** +Y up, the model's front toward +Z (glTF's own
  convention; glTFast converts to Unity's axes), meters, the pivot at the center of
  the bounding box, scaled so the largest dimension is **1.0**. A lab's `scale`
  therefore means the same on a provided model as on a primitive and on the
  built-in spheres, which use Unity's sphere mesh: 1 m across at scale 1. (Their
  prefabs carry other scales, 0.05 to 5, but a lab's `scale` replaces those.) The
  headset **does not correct** a model that breaks this: it logs one whose largest
  side is more than 0.1 m away from 1 m, or whose center is more than 0.1 m from
  its pivot, and shows it as it is. Provisioning is what makes a model fit.
- **Budgets (Quest 3):** at most **50,000 triangles** per model (an error) and
  **300,000** across the provided models in one module, every object counted (a
  warning: the headset shows one module at a time). Images inside a GLB at most
  **2048 px** on the long side. The headset logs a model over the budget and
  still shows it. **Not measured yet:** the project has no measured limits for
  Quest 3, so these are starting numbers until someone measures on a device.
- **Materials:** glTF PBR metallic-roughness; translucent parts use alpha `BLEND`.

### The lab's `color` on a provided model

A model's own colors carry meaning (a molecule's element colors, a heart's
chambers), so the lab's `color` paints **only materials named `tint`**; every
other material keeps its own color. A model meant to take the lab's color (the
#109 shapes) is built with one material named `tint`. A model with no `tint`
material ignores `color`, and `validate` warns when an object sets one on it.
Shapes, the placeholder and built-in prefabs have one material, which always takes
the color *(headset)*. A lab's `texture` on a provided model is ignored the same way
unless it has a `tint` material, which then takes the texture too. The headset
compares the material's name ignoring case; a builder writes `tint`.

Quest3_CyberAR#40 as first written painted every material without a base texture
instead. That paints over a molecule's element colors (the molecule, DNA and crystal
builders use no textures), so the headset takes this rule from here.

### Colliders and clicking *(headset)*

Shapes carry their own collider and built-in prefabs keep theirs. A provided model
has none until a behaviour needs one, and then gets a sphere sized to its bounds.

`pointerReceiver` maps onto the XR Interaction Toolkit: with no payload or
`draggable: false` the object can be hovered and selected; with `draggable: true`
it can be grabbed and moved (no throwing). It runs on the host only, like the
motion components. It makes an object *receive* a click; what a click *does* is
not defined yet.

### Networked objects *(headset)*

A primitive or provided model can't have its own `…Networked` prefab. They all
spawn through one generic container (`Resources/Prefabs/labObject`, networked
`Resources/Networked/Prefabs/labObjectNetworked`), and each headset fills its
copy with the same visual, built locally from the same `prefab` value. So **every
headset in a session needs the same bundle**: a headset without the model file
shows the placeholder. `labObject` is the headset's own name: a lab object that
names it would be an empty container with nothing to see, so `validate` lists it as
missing.

## Textures (`Textures/<texture>.jpg`)

- A `SceneObject.texture` value is the file's name without its extension. Every
  texture loads from the zip, the moon-lab maps (`2k_earth_daymap`, `2k_moon`,
  `2k_sun`, `balldimpled`) included, so every texture the lab names ships in
  `Textures/`.
- **JPEG**, sRGB, at most **2048 px** on the long side; power-of-two sizes are not
  required. (The headset loads every file in `Textures/`, PNG included, under its
  name without the extension, exact case; the bundle keeps to `.jpg`.)
- `balldimpled` is not in the app; it has no public source (the seed list records
  it without a file) and comes from the moon lab's own zip.

## Colors

`color` and `childColor` are RGBA, **each 0–255** (the json_lab schema). The
headset rounds each value to a whole number, clamps it to 0–255 and divides by
255 *(headset)*. Text colors (`textMeshPro.color`) are read the same way. So
`[100, 149, 237, 255]` shows as cornflower blue. (The old bridge on
`jw-expermiments` passed the values straight into Unity's 0–1 `Color`, which
turned every channel from 1 to 254 into full intensity; the current app doesn't.)

**The bundle carries 0–255; the headset also reads 0–1.** Some labs write 0–1
instead (530 colors in 24 of the 92 wave-2 labs with colors). The headset reads a
color as 0–1 when none of its values is above 1, and as 0–255 otherwise. That guess
is wrong for a 0–255 color that is nearly black (`[1, 1, 1, 1]` shows as white), so
the bundle doesn't rely on it: `validate` warns about a color with all four values
at most 1, and narration converts the bundled copy with
`bundle.normalize_colors()` (`narrate_lab.bundled_lab`).

## Credits (`CREDITS.txt`)

UTF-8 plain text at the bundle root, written by provisioning from the library's
records. Every CC-BY asset in the bundle is listed (CC0 and public-domain assets
may be), one block each, separated by a blank line:

```
Textures/2k_moon.jpg
  "2k_moon" by Solar System Scope (https://www.solarsystemscope.com/textures/)
  License: CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/)
  Changes: none
```

The Solar System Scope maps are CC-BY, so a bundle with any of them needs this file.

## What `bundle.py validate` checks

On top of the narration checks (NARRATION.md):

- **Errors:** a subfolder or a wrong extension in `Models/` or `Textures/`; a GLB
  that isn't readable glTF 2.0, needs an unsupported extension, points outside
  itself, is over 50,000 triangles, or has an image that isn't PNG/JPEG or is over
  2048 px; a texture that isn't a JPEG or is over 2048 px; a `CREDITS.txt` that
  isn't UTF-8.
- **Missing** (`Report.missing`): a `prefab` that is no built-in or shape with no
  `Models/<prefab>.glb`, a shape name in the wrong case, the headset's own `labObject`, and a `texture` with no
  `Textures/<texture>.jpg` (with a hint when a file differs only in case). The
  headset shows a placeholder, so these are errors only with `--complete`
  (`validate_bundle(..., complete=True)`), the check provisioning (#113) runs on its
  finished bundle. Narration bundles of labs no one has provisioned yet still pass.
- **Warnings:** model or texture files no object uses; a module over 300,000
  triangles of provided models; a `color` or `texture` on a model with no `tint` material, on the object
  or in a clip change; 0–1
  colors; a lab that names `demoButtonPrefab`; a built-in prefab not written in the
  app's own spelling (`sunPrefab` for `SunPrefab`).

```
python "Code/Narration/bundle.py" validate <Name>Lab.zip
python "Code/Narration/bundle.py" validate --complete <Name>Lab.zip
```

The validator reads headers only (GLB JSON and image sizes): it does not render a
model or check its bounds. Provisioning normalizes and checks those when it builds
or fetches a model (PROVISIONING.md).

## Checked against the headset

Quest3_CyberAR branch `claude/vibrant-brown-lbjvh3` at `cb042b2` (Quest3_CyberAR#40
plus the `tint` commit); paths are under `Unity_Project/Quest3_CyberAR(MR)/`.
Read from the code; none of it has been seen running on a headset.

| What | Where | Result |
|---|---|---|
| Reads json_lab v2.0, and only that | `Assets/Scripts/Lab/Format/LabParser.cs:21,44` | Agrees. Unknown keys (`narration`, `changeMeaning`) are ignored |
| Lookup order: model, shape, built-in prefab, placeholder | `Assets/Scripts/Lab/Bridge/Bridge.cs:477` (`resolveSource`) | Agrees |
| The twelve shapes and their sizes | `Assets/Scripts/Lab/Bridge/LabShapes.cs:103-137` | Agrees; `bundle.PRIMITIVES` holds the same names |
| Colors: 0–255, or 0–1 when no value is above 1 | `Assets/Scripts/Lab/Format/ColorJsonConverter.cs:86-110` | Agrees; the bundle always writes 0–255 |
| `color` on a model paints only `tint` materials | `Bridge.cs:114,829` (`TintMaterialName`, `isTintMaterial`) | Agrees; **not compiled yet** |
| Built-in sphere is 1 m across at scale 1 | `reference/lab-format/object-sources.md`, "The palette spheres, measured" | Agrees |
| Built-in prefabs | `Assets/Resources/Prefabs/`, `Assets/Resources/Networked/Prefabs/` | The contract's list, plus `demoButtonPrefab` and `labObject` (the headset's own) |
| Models load from `Models/*.glb`, names ignoring case | `Assets/Scripts/Media/MediaCatalogue.cs:88,521`, `Assets/Scripts/Media/ModelLibrary.cs:47,90` | Agrees |
| Model budgets and size check: logged, never refused | `ModelLibrary.cs:38,41,44` | Agrees: 50,000 triangles, 2048 px, 0.1 m tolerance. No per-module total on the headset |
| Textures load from the zip by name without extension | `MediaCatalogue.cs` (`GetTexture`) | Agrees |
| `balldimpled` | named only in the moon lab JSON; no such asset in the app | Comes from that lab's zip |
| `CREDITS.txt` doesn't disturb the loader | `MediaCatalogue.cs:88` (four folders and a root `.json` are read) | Agrees |
| Networked spawn through one container | `Bridge.cs:101,374-375` (`labObject`) | Agrees |
| `pointerReceiver` | `Bridge.cs:1110-1142` | Agrees |
| glTF importer | `Packages/manifest.json:3` | glTFast 6.8.0 |
| Budgets measured on a device | nothing in the code, docs or issues | Not measured |

One more thing a bundle for testing needs: the test scene (the only scene built)
doesn't download. It opens `lab_resources/FullTransmissionLab/`
(`Assets/Scripts/Core/LabManager.cs:203`), so a bundle staged for it is named
`FullTransmissionLab` (`--bundle-name`).

## Still open

1. Everything above, seen on a headset (`Code/Provisioning/HEADSET_TEST.md`).
2. The budgets, measured on a Quest 3.
3. What a click on an object does.
4. Text size. `json_lab.py` describes `fontSize` as "72pt font is 1 m tall" and allows
   20-80, but the moon lab writes `fontSize` 1 at scale 0.6 for a heading read from
   2.5 m. Both can't be right; the test bundle's labels (`Code/Provisioning/HEADSET_TEST.md`)
   show which on the device.

`Code/Provisioning/headset_test_bundle.py` builds a bundle that exercises every rule
above, and `HEADSET_TEST.md` beside it says what each object should look like.

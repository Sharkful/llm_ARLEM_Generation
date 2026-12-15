# Headset contract: the lab resources zip (#105)

What a lab resources zip carries and how the headset loads it. Narration (#92,
`Code/Narration/`) and provisioning (#103, `Code/Provisioning/`) both write into
the same zip; the headset importer (Quest3_CyberAR#39) reads it.
`Code/Narration/bundle.py validate` checks every rule here that can be checked from
the files; the rules it can't check are marked *(headset)*.

**Status:** this repo's side, written 2026-12-15. Items marked **to confirm** are
proposals until the importer's author agrees or changes them; when they do, this
file and `bundle.py` change together.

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
2. **A primitive name** (exact case): the headset makes Unity's built-in shape
   itself; no file is shipped.

   | Name | Unity primitive | Size at scale 1 |
   |---|---|---|
   | `spherePrimitive` | Sphere | 1 m across |
   | `cubePrimitive` | Cube | 1 m cube |
   | `planePrimitive` | Plane (rescaled from Unity's 10 m) | 1 m x 1 m, facing +Y |
   | `quadPrimitive` | Quad | 1 m x 1 m, facing -Z |
   | `capsulePrimitive` | Capsule | 0.5 m across, 1 m tall |
   | `cylinderPrimitive` | Cylinder | 0.5 m across, 1 m tall |

   The rule is the same as for provided models: the largest dimension is 1 m at
   scale 1. **To confirm:** the reserved names (`cubePrimitive` etc.).
3. **A built-in prefab** from `Resources/Prefabs/<prefab>` (networked:
   `Resources/Networked/Prefabs/<prefab>Networked`), compared ignoring case as
   Unity's `Resources.Load` does: `SunPrefab`, `moveableSphere`, `clickableSphere`,
   `tinySphere`, `textPrefab`, `robotIdle` (and `demoPrefab`, the module's own
   object).
4. Otherwise a **placeholder**: a neutral gray `cubePrimitive` with the object's
   position, scale, components and children, and a log line naming the prefab. The
   object is never skipped, so clip changes and components that refer to it still
   work.

The extra shapes Unity lacks (arrow, ring or torus, cone, dome, grid, rounded
panel; #109) ship as provided models in `Models/` like any other, until the app
builds them in (Quest3_CyberAR#39) and this table gains their names.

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
  therefore means the same on a provided model as on a primitive. **To confirm:**
  the built-in sphere is 1 m across at scale 1 (Unity's sphere is).
- **Budgets (Quest 3):** at most **50,000 triangles** per model (an error) and
  **300,000** across the provided models in one module, every object counted (a
  warning: the headset shows one module at a time). Images inside a GLB at most
  **2048 px** on the long side. **To confirm** on the device.
- **Materials:** glTF PBR metallic-roughness; translucent parts use alpha `BLEND`.

### The lab's `color` on a provided model

A model's own colors carry meaning (a molecule's element colors, a heart's
chambers), so the lab's `color` paints **only materials named `tint`**; every
other material keeps its own color. A model meant to take the lab's color (the
#109 shapes) is built with one material named `tint`. A model with no `tint`
material ignores `color`, and `validate` warns when an object sets one on it.
Primitives and built-in prefabs are colored as today *(headset)*. **To confirm.**

### Colliders *(headset; decided 2026-11-10)*

A behaviour that needs a collider (e.g. `pointerReceiver`) adds one when it is
added. A primitive uses its own mesh; a provided model gets a sphere scaled to
roughly the model's size.

### Networked objects *(headset)*

A primitive or provided model can't have its own `…Networked` prefab. Proposal:
one generic networked container that each headset fills with the same visual,
built locally from the same `prefab` value. **To confirm.**

## Textures (`Textures/<texture>.jpg`)

- A `SceneObject.texture` value is the file's name without its extension. Every
  texture loads from the zip, the moon-lab maps (`2k_earth_daymap`, `2k_moon`,
  `2k_sun`, `balldimpled`) included, so every texture the lab names ships in
  `Textures/`.
- **JPEG**, sRGB, at most **2048 px** on the long side; power-of-two sizes are not
  required.
- `balldimpled` has no public source (the seed list records it without a file); it
  comes from the moon lab's own resources.

## Colors

`color` and `childColor` are RGBA, **each 0–255** (the json_lab schema), and the
headset divides by 255 *(headset; **to confirm**)*.

Why it matters: the bridge on `jw-expermiments` passes the values straight into
Unity's `new Color(r, g, b, a)`, which expects 0–1. That renders 0 and 255 right
(which is all the moon lab uses) but turns every channel from 1 to 254 into full
intensity, so `[100, 149, 237, 255]` shows as white. The wave-2 labs use mid-range
channels in 1,641 colors.

Some labs write 0–1 instead (530 colors in 24 of the 92 wave-2 labs with colors).
A color with all four values at most 1 is read as 0–1, since read as 0–255 it would
be invisible black. `validate` warns about them, and the bundled copy is converted
with `bundle.normalize_colors()`.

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
- **Missing** (`Report.missing`): a `prefab` that is no built-in or primitive with no
  `Models/<prefab>.glb`, a primitive name in the wrong case, and a `texture` with no
  `Textures/<texture>.jpg` (with a hint when a file differs only in case). The
  headset shows a placeholder, so these are errors only with `--complete`
  (`validate_bundle(..., complete=True)`), the check provisioning (#113) runs on its
  finished bundle. Narration bundles of labs no one has provisioned yet still pass.
- **Warnings:** model or texture files no object uses; a module over 300,000
  triangles of provided models; a `color` on a model with no `tint` material; 0–1
  colors.

```
python "Code/Narration/bundle.py" validate <Name>Lab.zip
python "Code/Narration/bundle.py" validate --complete <Name>Lab.zip
```

The validator reads headers only (GLB JSON and image sizes): it does not render a
model or check its bounds. Provisioning normalizes and checks those when it builds
or fetches a model (PROVISIONING.md).

## Still to confirm with the importer's author

1. The primitive names, and the sizes in the table above.
2. That the built-in sphere is 1 m across at scale 1.
3. The budgets, measured on a Quest 3.
4. The `tint` material rule.
5. That the headset divides colors by 255.
6. The networked container.
7. Whether `balldimpled` is in the app or only in the moon lab's zip.

# Headset contract: the lab resources zip (#105)

What a lab resources zip carries and how the headset loads it. Narration (#92,
`Code/Narration/`) and provisioning (#103, `Code/Provisioning/`) both write into
the same zip; the headset importer (Quest3_CyberAR#39) reads it.
`Code/Narration/bundle.py validate` checks every rule here that can be checked from
the files; the rules it can't check are marked *(headset)*.

**Status: not settled.** Every assumption was checked on 2026-12-15 against the
headset's `master` (`e3cb828`; "Checked against the headset" below cites it). But an
importer already exists as a draft pull request, Quest3_CyberAR#40 (2026-11-16,
compiled, not yet run on a headset), and it was not read when this file was written.
It differs from this file in the places listed under "Differences from the importer
in Quest3_CyberAR#40". Until the owner picks a side for each, treat those rules as
open. This file and `bundle.py` change together.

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
2. **A primitive name**: the headset makes Unity's built-in shape itself; no file
   is shipped. A bundle writes the name exactly as below (`validate` insists); the
   headset matches it ignoring case, as it does built-in prefabs.

   | Name | Unity primitive | Size at scale 1 |
   |---|---|---|
   | `spherePrimitive` | Sphere | 1 m across |
   | `cubePrimitive` | Cube | 1 m cube |
   | `planePrimitive` | Plane (rescaled from Unity's 10 m) | 1 m x 1 m, facing +Y |
   | `quadPrimitive` | Quad | 1 m x 1 m, facing -Z |
   | `capsulePrimitive` | Capsule | 0.5 m across, 1 m tall |
   | `cylinderPrimitive` | Cylinder | 0.5 m across, 1 m tall |

   The rule is the same as for provided models: the largest dimension is 1 m at
   scale 1. Each keeps Unity's own collider (box, sphere, capsule; mesh for the
   plane and quad), and takes `color` and `texture` like a built-in sphere.
3. **A built-in prefab** from `Resources/Prefabs/<prefab>` (networked:
   `Resources/Networked/Prefabs/<prefab>Networked`), compared ignoring case as
   Unity's `Resources.Load` does: `SunPrefab`, `moveableSphere`, `clickableSphere`,
   `tinySphere`, `textPrefab`, `robotIdle` (and `demoPrefab`, the module's own
   object). The app also has `demoButtonPrefab`, its own nav button, which it adds
   to every module itself; a lab shouldn't name it (`validate` warns).
4. Otherwise a **placeholder**: a neutral gray `cubePrimitive` with the object's
   position, scale, components and children, and a log line naming the prefab. The
   object is never skipped, so clip changes and components that refer to it still
   work. A `Models/` file that fails to load gets the placeholder too. The
   placeholder ignores the lab's `color` and `texture`, so it always looks like one.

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
  therefore means the same on a provided model as on a primitive and on the
  built-in spheres, which use Unity's sphere mesh: 1 m across at scale 1. (Their
  prefabs carry other scales, 0.05 to 5, but a lab's `scale` replaces those.) The
  headset re-centers and re-scales a model that doesn't follow this and logs it.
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
Primitives and built-in prefabs are colored as today (their one root material)
*(headset)*. A lab's `texture` on a provided model is ignored the same way unless
it has a `tint` material, which then takes the texture too.

### Colliders *(headset; decided 2026-11-10)*

A behaviour that needs a collider (e.g. `pointerReceiver`) adds one when it is
added. A primitive uses its own; a provided model gets a sphere scaled to
roughly the model's size.

**Nothing is clickable yet.** The app has no `PointerReceiver` component (it came
from a library the app no longer uses), so a lab asking for one gets a log line
and an object that doesn't respond. Until it is replaced, the collider rule has
nothing to act on; the importer exposes the helper the replacement will call.

### Networked objects *(headset)*

A primitive or provided model can't have its own `…Networked` prefab. They all
spawn through one generic networked container
(`Resources/Networked/Prefabs/labObjectNetworked`), and each headset fills its
copy with the same visual, built locally from the same `prefab` value. So **every
headset in a session needs the same bundle**: a headset without the model file
shows the placeholder.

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

**The headset never guesses a 0–1 color.** Some labs write 0–1 instead (530 colors
in 24 of the 92 wave-2 labs with colors); the headset reads `[1, 0.5, 0, 1]` as
nearly black. So the bundle must carry 0–255: `validate` warns about a color with
all four values at most 1, and the bundled copy is converted with
`bundle.normalize_colors()`.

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
  colors; a lab that names `demoButtonPrefab`.

```
python "Code/Narration/bundle.py" validate <Name>Lab.zip
python "Code/Narration/bundle.py" validate --complete <Name>Lab.zip
```

The validator reads headers only (GLB JSON and image sizes): it does not render a
model or check its bounds. Provisioning normalizes and checks those when it builds
or fetches a model (PROVISIONING.md).

## Checked against the headset

Quest3_CyberAR `master` at `e3cb828`; paths are under
`Unity_Project/Quest3_CyberAR(MR)/Assets/`.

| What | Where | Result |
|---|---|---|
| Reads json_lab v2.0, and only that | `Scripts/Lab/Format/LabParser.cs:21,44` | Agrees. No conversion is needed; unknown keys (`narration`, `changeMeaning`) are ignored |
| Colors are 0–255 and divided by 255; no 0–1 guess | `Scripts/Lab/Format/ColorJsonConverter.cs:51-75,101-104`, `ObjectProps.cs:46`, `Scripts/Lab/Bridge/Bridge.cs:538` | Agrees |
| Built-in sphere is 1 m across at scale 1 | `Resources/Prefabs/clickableSphere.prefab:44,109` (Unity's sphere mesh, collider radius 0.5); `Bridge.cs:453` (the lab's `scale` replaces the prefab's) | Agrees |
| Built-in prefabs | `Resources/Prefabs/`, `Resources/Networked/Prefabs/` | The contract's list, plus `demoButtonPrefab` (the nav button). `demoPrefab` has no networked twin: it is a module prefab |
| `Resources.Load` ignores case | Unity's documentation says so; the code doesn't settle it | Not checked on a device. A bundle should still write names in the app's case |
| Textures load from the zip by name without extension | `Scripts/Media/MediaCatalogue.cs:84,367-370,543-565`, `Bridge.cs:525` | Agrees |
| `balldimpled` | named only in the moon lab JSON; no such asset in the app | Comes from that lab's zip |
| `Models/` and `CREDITS.txt` don't disturb the loader | `MediaCatalogue.cs:84,154` (only `Audios`, `Textures`, `Videos` and a root `.json` are read) | Agrees |
| Networked spawn | `Bridge.cs:327-345` (one `<prefab>Networked` per prefab, skipped when absent) | The container, the placeholder and the primitives are new (Quest3_CyberAR#39) |
| `pointerReceiver` | `Bridge.cs:728-743` | The component doesn't exist in the app |
| glTF importer | `Packages/manifest.json` | None before #39; #39 adds glTFast (`com.unity.cloud.gltfast` 6.x) |
| Budgets | nothing in the code, docs or issues | Not measured |

One more thing a bundle for testing needs: the test scene (the only scene built)
doesn't download. It opens `lab_resources/FullTransmissionLab/`
(`Scripts/Core/LabManager.cs:203-209`), so a bundle staged for it is named
`FullTransmissionLab` (`--bundle-name`).

## Differences from the importer in Quest3_CyberAR#40

From that pull request's `reference/lab-format/object-sources.md`. Each row needs one
side to change.

| Rule | This file | Quest3_CyberAR#40 |
|---|---|---|
| The lab's `color` on a provided model | paints only materials named `tint` | paints every material with no base texture (so a molecule's element colors are painted over) |
| `cylinderPrimitive` at scale 1 | 0.5 m across, 1 m tall | 1 m across, 1 m tall |
| Shape names | six; other shapes ship as models | twelve: also `arrowPrimitive`, `conePrimitive`, `torusPrimitive`, `domePrimitive`, `gridPrimitive`, `panelPrimitive` |
| 0-1 colors | the headset never guesses; the bundle converts | read as 0-1 when no channel is above 1 (a bundle that carries 0-255 works either way) |
| `Models/` file name | matched exactly | matched ignoring case (a bundle that writes exact names works either way) |
| `pointerReceiver` | no such component; nothing is clickable | mapped to the XR Interaction Toolkit (click, or grab when `draggable`), host only |
| Size check on a model | re-centered and re-scaled when off | logged when off, shown as is |

The rest agrees: the lookup order, the placeholder, the one generic networked
container, the budgets (logged, not refused), GLB with embedded images, and
`Textures/` by name.

## Still open

1. The budgets, measured on a Quest 3.
2. A replacement for `PointerReceiver` on the headset (clicking and dragging).
3. Text size. `json_lab.py` describes `fontSize` as "72pt font is 1 m tall" and allows
   20-80, but the moon lab writes `fontSize` 1 at scale 0.6 for a heading read from
   2.5 m. Both can't be right; the test bundle's labels (`Code/Provisioning/HEADSET_TEST.md`)
   show which on the device.

`Code/Provisioning/headset_test_bundle.py` builds a bundle that exercises every rule
above, and `HEADSET_TEST.md` beside it says what each object should look like.

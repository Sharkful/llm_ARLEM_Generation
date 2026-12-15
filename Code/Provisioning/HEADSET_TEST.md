# Headset importer test: what to load and what you should see

A small bundle that exercises every rule in `Code/HEADSET_CONTRACT.md` on a Quest 3
(#105; headset side Quest3_CyberAR#39). `headset_test_bundle.py` builds it; nothing
here has been seen on a device yet, so treat every line below as a prediction to check.

## Build the bundle (Windows, PowerShell, project venv active)

```powershell
python "Code/Provisioning/library.py" seed --only 2k_moon
```

```powershell
python "Code/Provisioning/headset_test_bundle.py"
```

It writes `Artifacts/Data/Provisioning/headset_test/FullTransmissionLab.zip` and prints
`OK`. The name is fixed: the headset's test scene opens `lab_resources/FullTransmissionLab/`
and nothing else. To check the zip again later:

```powershell
python "Code/Narration/bundle.py" validate --complete "Artifacts/Data/Provisioning/headset_test/FullTransmissionLab.zip"
```

## Prepare the headset app (once, in the Quest3_CyberAR project)

Use the branch `claude/vibrant-brown-lbjvh3`. It is the importer from Quest3_CyberAR#40
plus one commit: a model takes the lab's color only on materials named `tint`. That
commit has never been compiled.

```powershell
git fetch origin claude/vibrant-brown-lbjvh3
```

```powershell
git checkout claude/vibrant-brown-lbjvh3
```

1. Open the project in Unity 6000.0.19f1 and let it recompile.
2. Run the compile check from the Quest3_CyberAR folder. If it reports errors, stop
   there and send them back:

   ```powershell
   python tools/compile_check.py
   ```

3. The glTF shader variants were generated for Quest3_CyberAR#40 already. If the two
   models show magenta on the headset, run **CyberLearnAR > Build glTF Shader Variants**
   and build again.
4. Build and install the app as usual.

## Put the bundle on the headset

From the Quest3_CyberAR folder, with the headset attached (this clears the lab already
on the device):

```powershell
python tools/stage_lab_bundle.py "<path to llm_ARLEM_Generation>\Artifacts\Data\Provisioning\headset_test\FullTransmissionLab.zip"
```

It should report 8 files pushed. With two headsets, stage both: each one builds the
models from its own copy.

## What you should see

Stand where you anchor the lab and look forward. Sizes are real: use a ruler or your
hand. Two headings float about 2.5 m away; the objects are 1.5 m away in three rows.

**Top row, left to right, each 20 cm and 30 cm apart, yellow label above:**

| Object | Should look like | Wrong if |
|---|---|---|
| `sphere + moon` | A 20 cm moon: gray, cratered, the map wrapped once around | Plain white (texture not applied); magenta (material missing) |
| `built-in sphere` | A light gray sphere **exactly the size of the moon** next to it | A different size: the size rule is off |
| `cube` | A 20 cm cube, soft cornflower blue | White or pure blue: the color range is being misread |
| `cylinder` | Orange, 20 cm tall, **20 cm** across | 40 cm tall: not resized |
| `capsule` | Medium green, 20 cm tall, **10 cm** across, round ends | 40 cm tall, or squashed ends |
| `quad` | A flat purple 20 cm square facing you | Invisible: it is facing away |

**Middle row, labels below:**

| Object | Should look like | Wrong if |
|---|---|---|
| `plane` | A light gray 20 cm square leaning back toward you like a book on a stand | 2 m across: not resized |
| `DNA (own colors)` | A 40 cm tall double helix, two turns, purple and gray backbones, rungs in green, red, yellow and blue. It may appear a moment after the rest | Magenta: the shader variants are missing (step 3 above). A gray cube: the file didn't load (see the log) |
| `arrow A` | A 30 cm arrow pointing up, **brick red**, with a **dark gray** ring at its base | Ring also red: the `tint` commit isn't in the build. Arrow white: the color didn't reach it |
| `arrow B` | The same arrow in **teal** | Same color as arrow A: the two share one material |

On each arrow's base ring are two small balls: a **green** one on the far side (toward
the headings) and a **white** one on **your left**. White on your right means the model
is mirrored; green on the near side means it is turned around.

**Bottom row, labels below** (the shapes the headset builds that Unity has no
primitive for; each fits a 20 cm cube):

| Object | Should look like | Wrong if |
|---|---|---|
| `arrow shape` | A brick red arrow 20 cm long pointing **up**, thin shaft, wider head | Pointing away from you or down: the arrow's forward isn't +Z |
| `cone` | A green cone, base 20 cm across, 20 cm tall, point up | Point down or sideways |
| `torus` | An orange ring 20 cm across leaning back toward you, tube about 4 cm thick | Seen edge-on as a bar: it isn't lying in the flat plane |
| `dome` | A blue half ball 20 cm across and 10 cm tall, flat side down | Flat side up |
| `grid` | A white 20 cm square of thin crossing lines leaning back toward you | A solid square |
| `panel` | A teal 20 cm board with rounded corners facing you, about 4 mm thick | Square corners; or its label missing |

**Text.** The headings should be about as big as the moon lab's (letters a few
centimeters tall). The schema says "72pt font is 1 m tall", which doesn't match how
the moon lab is written; these labels are sized the moon lab's way. If they are far too
big or too small, note which: it decides what generated labs should write.

**Clips** (each clip's audio is a short beep; use the next-clip button):

1. *At rest*: as above.
2. *Colors and a move*: the cube turns mustard yellow, arrow A turns teal (now matching
   arrow B, ring still gray), and the moon rises 12 cm with its label.
3. *Hide and resize*: the DNA and its label disappear, the capsule grows to 30 cm tall,
   the quad turns orange.

**With a second headset** joined to the same session, it should show the same objects
in the same places, with the same colors after each clip.

## The placeholder

```powershell
python "Code/Provisioning/headset_test_bundle.py" --placeholder
```

This adds one object whose prefab nothing provides (the zip then fails
`validate --complete`, on purpose). On the headset a **20 cm cube** labelled
`placeholder` appears at the right end of the middle row. It is a 20 cm cube in
**orange**, the color the lab gives it (the placeholder takes the lab's color; unasked,
it is gray), and the log has an error naming `nobodyHasThisPrefab`. Wrong if: nothing
appears there, or its label is missing.

## Not covered

- Clicking or dragging (`pointerReceiver`). The headset's own test lab,
  `reference/lab-format/object-sources-test.json` in Quest3_CyberAR, covers it.
- The triangle and texture budgets: this bundle is far below them.
- A full provisioned lab (#113).

## If something is wrong

The app's log names what it couldn't do. Search it for `placeholder`, `tint`, `Model`,
`Shader` and `glTF`:

```powershell
adb logcat -d -s Unity | Select-String "placeholder|tint|Model|Shader|glTF|ERROR"
```

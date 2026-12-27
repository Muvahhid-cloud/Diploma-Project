# Picture test set (S6)

The pictures the house generator is measured on: photos or renders of houses the platform
should be able to reproduce, each with a checklist of what it shows. Progress is measured as a
**fidelity score** (0-100) of the house built from each picture, not by eye. Two scores are
measured on the built model, and the headline is their mean:

- **parts** (`<name>.json`, `evals/checklist.py`): are the right parts there (storeys, roof type,
  garage, porch, skins, enough windows)?
- **shape** (`<name>.trace.json`, `evals/shape.py`): do the elevations match (outline, visible
  roof surfaces, position and size of windows and doors)?

A picture without a trace shows its parts score only and is not in the mean. Not measured yet:
materials beyond the checklist, colours, and surface detail such as timber framing.

## Adding a picture

1. Put the picture here as `<name>.png` / `.jpg` / `.jpeg` / `.webp` / `.pdf` (short lower-case
   name, e.g. `craftsman-01.jpg`).
2. Write `<name>.json` (checklist version 2, `evals/checklist.py`):

   ```json
   {
     "version": 2,
     "source": "Where the picture came from, in one sentence.",
     "expect": {
       "storeys": 2,
       "main_roof": ["hip"],
       "roof_volumes": {"min": 2},
       "roof_bands": ["front"],
       "garage": true,
       "garage_door_facade": "front",
       "porch": true,
       "skins": [{"facade": "front", "storey": 0, "any_of": ["cladding_stone"]}],
       "windows_min": {"front": 4}
     }
   }
   ```

   List only what is clearly visible; leave out what is hidden or unsure (unlisted items are not
   scored). Facades are as seen from the street: `front`, `rear`, `left`, `right`. Skins are
   library finish ids: `exterior_wall` (plaster), `concrete`, `concrete_panel_graphite`,
   `cladding_oak_light`, `cladding_timber`, `brick`, `cladding_metal_dark`, `cladding_stone`.
   Never change a checklist to match a result.

3. Write `<name>.trace.json` if the picture has straight elevations (`front`, `rear`, `left`,
   `right`; leave out a view photographed at an angle). Points are pixels in one view's panel
   scaled to `panel_width`, y down:
   - `ground`: the ground line at the house;
   - `skyline`: the outline's top edge from left to right, porches included, chimneys and
     outside stairs left out;
   - `roofs`: polygons of the visible roof surfaces (slopes, a flat roof's edge band, canopies),
     not gable walls or the thin verge boards;
   - `openings`: `kind` (`window`, `door`, `garage`) and `box` (left, top, right, bottom); attached
     windows are one opening, basement windows are left out.

   Trace from the picture only, before looking at the built house, and never change a trace to
   match a result.

## Running

From `apps/api` (temp files stay on the project drive):

```bash
python -m evals.picture_batch replay
```

Free: rebuilds every picture from its last saved reading with the current engine and scores it.
Run it after every engine step.

```bash
python -m evals.picture_batch read --yes
```

Paid: the real AI reads every picture again (about 1-3 cents each). Needed once per new picture
and after a change to the reading prompt. Ask before running it.

Results go to `.tmp/pictures/` at the repository root: `results.json` (this run: score, missed
items with measured values, facts), `<name>.shape.png` (picture above, built house below, per
view), `readings/` (the last reading of each picture) and
`history.jsonl` (one line per run: date, engine and prompt versions, mean and per-picture
scores). Each run prints the change against the previous one.

## Guard against setbacks

`readings/` and `readings-corner/` hold one saved reading per picture (whole sheet; one corner photo).
`readings-corrected/` holds five corner photos with the wall corners put right by hand.
`python -m evals.picture_guard` rebuilds and scores all of them (free, about 25 s) against
`../picture_baseline.json`; the test suite does the same. After a deliberate improvement run it
with `--accept` and say in the commit which houses changed and why. A new problem picture: add it
here with its checklist, trace and reading first, then fix the cause.

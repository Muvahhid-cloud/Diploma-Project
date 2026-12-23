# Picture test set (S6)

The pictures the house generator is measured on: photos or renders of houses the platform
should be able to reproduce, each with a checklist of what it shows. Progress is measured as a
**fidelity score** (0-100) of the house built from each picture, not by eye.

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

## Running

From `apps/api` (temp files stay on the project drive):

```bash
python evals/picture_batch.py replay
```

Free: rebuilds every picture from its last saved reading with the current engine and scores it.
Run it after every engine step.

```bash
python evals/picture_batch.py read --yes
```

Paid: the real AI reads every picture again (about 1-3 cents each). Needed once per new picture
and after a change to the reading prompt. Ask before running it.

Results go to `.tmp/pictures/` at the repository root: `results.json` (this run: score, missed
items with measured values, facts), `readings/` (the last reading of each picture) and
`history.jsonl` (one line per run: date, engine and prompt versions, mean and per-picture
scores). Each run prints the change against the previous one.

# ICON field graph

Which process of an ICON time step writes a field, which ones read it, and in
what order. Covers the atmosphere with AES physics: fields that change during
time stepping and diagnostics computed for output.

Browse it at <https://c2sm.github.io/icon-field-graph/>, or open
`docs/index.html`, which is one file and works offline. `docs/graph.json` has the
same data.

The URL keeps the page, the opened schemes and the search text, so copy it to
share what you see.

## Rebuild

```sh
git clone --depth 1 --branch icon-2026.10-public \
  https://gitlab.dkrz.de/icon/icon-model.git .cache/icon-model
git -C .cache/icon-model submodule update --init --depth 1 \
  externals/jsbach externals/iconmath externals/rte-rrtmgp
uv run icon-field-graph build .cache/icon-model
```

Needs `gfortran` for the preprocessor. Any other ICON checkout works too, pass
`--tag` if the links should point to another release.

The build prints what changed since the last one, and corrections that no longer
match the code.

## Change the graph

| File                       | Content                                                 |
| -------------------------- | ------------------------------------------------------- |
| `config/icon.yaml`         | Processes, configuration switches, helpers with effects |
| `config/corrections.yaml`  | Edges to add or remove by hand, with the reason         |
| `config/descriptions.yaml` | One or two lines per field                              |

## How it works

The build follows one time step through the Fortran code, starting at
`perform_nh_timeloop`. It binds arguments, pointers and type-bound procedures,
skips branches that the configuration switches off, and records each access to a
field.

A read means that a process needs the value from before it started. Reading back
something the process has just computed does not count. All optional diagnostics
count as switched on.

Edges are `extracted`, `manual` (from `corrections.yaml`) or `uncertain` (drawn
dashed).

Some processes are split into steps, with `steps` in `config/icon.yaml`. By
default a process splits at the calls of the first routine below it that makes
more than one. A process that is mostly one long routine lists ranges instead,
each starting at a line that matches a pattern. The build stops if a pattern
does not match exactly one line. Local arrays that one step passes to a later
one become fields of their own, named `<process>/<array>`. The predictor and
corrector split the same routine and share its arrays, named `solve_nh/<array>`
after their parent. Without a comment on the declaration, their description
says what they are first computed from, or which field they copy.

## Checks

`verification/readings` has a second list of all reads, writes and halo
exchanges, made by agents that read the code without seeing the extraction.
`verification/step_readings` does the same for the steps.
`verification/settled.yaml` explains the remaining differences.

```sh
uv run icon-field-graph compare
uv run icon-field-graph compare --steps
uv run pytest
```

## Limits

- Only the regular time step, not the first one, and only one domain.
- JSBACH is one process. Only the fields it exchanges are included.
- Loop bounds are not analysed. If a process overwrites only some levels of a
  field and then reads others, the read can be missing.
- Time averages and interpolation to pressure or height levels are left out.
- Local arrays are only followed when they own their memory. Module variables
  that are not fields, like the input copies of the microphysics, are not.

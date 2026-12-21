# Reading the steps of a process by hand

You list what each step of one process reads, writes and halo-exchanges, by
reading the Fortran source. The list is later compared with one a script
extracted, so it must come from the source alone. Read `INSTRUCTIONS.md` next to
this file first: its configuration, field names and rules hold here too, with
the changes below. Do not open anything else in this repository.

## Steps

Your task names the steps of the process and where each one is in the source.
A step runs from its start to the start of the next one.

- Prepare: everything the process does before its first step, including the
  routines that lead to it.
- Finish: everything after the last step, including the rest of those routines.

## What counts, per step

- write: the step changes the field or array.
- read: the step uses the value the field or array had before the step started.
  Reading back what the same step has already fully overwritten is not a read.
- halo: as in `INSTRUCTIONS.md`.

## Local arrays

Besides model fields, list the local arrays that one step writes and a later
step of the same process reads. Name them `<process>/<name>`, where the name is
that of the variable that owns the memory (the local array of the routine that
declares it, not the dummy argument it is passed as). For example an array
`zqv` declared in `cloud_mig` and passed to a routine as `qv` is `mig/zqv`.
Leave out arrays that are only used inside one step. Arrays of a routine
called inside a step are new in each call, so they never go from one step to
another.

The predictor and corrector run the same lines of `solve_nh`, the predictor
first, in one call. Arrays that a predictor step writes and a corrector step
reads count as well. Name the arrays of `solve_nh` `solve_nh/<name>` in both.

## Output

Write JSON to the path given in your task, nothing else in the repository:

```json
{
  "<step id>": {
    "reads": {"prog.vn": "src/…/file.f90:123", "mig/zqv": "src/…:45"},
    "writes": {"diag.vt": "src/…/file.f90:456"},
    "halos": [{"place": "src/…/file.f90:789", "fields": ["prog.vn"]}]
  }
}
```

One place per entry is enough. Add `"notes"` to a step for anything you are
unsure about.

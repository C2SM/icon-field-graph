# Reading field accesses by hand

You independently list which model fields each process of ICON reads, writes and
halo-exchanges, by reading the Fortran source. Your list is later compared with
one a script extracted, so it must come from the source alone. Do not open
anything in this repository except this file and the source below,
and do not write a parser that does the job for you. `grep` to navigate is fine.

Source: `.cache/icon-model` (read-only)

## Configuration

Atmosphere only, `iforcing = iaes` (AES physics), one domain, no nesting, no
limited area, no nudging, no IAU, no ART, no ComIn, no deep atmosphere, no
ocean coupling. Fortran code path, not OpenACC, not icon4py. Microphysics
through `interface_cloud_mig`. `use_tmx = .TRUE.`, `turb = 2`, JSBACH on,
`l_atm_energy = .TRUE.`, `lhdiff_q = .FALSE.`, `lmoist_thdyn = .FALSE.`. Not the
first time step, not a restart, `linit_dyn = .FALSE.`.

Off: two-moment microphysics, `vdf`, Cariolle, CLEO. All other switches: follow
every branch. All optional diagnostics count as allocated, so code under
`IF (ASSOCIATED(x))` runs.

## What counts

- write: the process changes the field anywhere, in any branch.
- read: the process uses the value the field had before the process started, in
  any branch. Reading back something the process itself has already fully
  overwritten is not a read. `x = x + dx` is a read and a write. A field that is
  only partly overwritten (some tiles, levels or an IF without ELSE) and then
  used is a read.
- halo: the field is passed to `sync_patch_array*` or a similar exchange.
- Follow calls down to the bottom. Declared INTENTs are hints, not evidence.
- A process does not include what a nested process does (see your task for which
  routines belong to another process).
- Skip static fields: grid, metrics, interpolation, external parameters, land
  masks, configuration. Skip purely local arrays.

## Field names

| Fortran                                     | Id                              |
| ------------------------------------------- | ------------------------------- |
| `p_nh_state(jg)%prog(..)%vn`                | `prog.vn`                       |
| `p_nh_state(jg)%prog(..)%tracer(:,:,:,iqv)` | `prog.tracer[qv]`, per species  |
| `p_nh_state(jg)%diag%temp`                  | `diag.temp`                     |
| `prep_adv(jg)%vn_traj`                      | `transport.vn_traj`             |
| `prm_field(jg)%rlds`                        | `phys.rlds`                     |
| `prm_field(jg)%qtrc_phy(:,:,:,iqv)`         | `phys.qtrc_phy[qv]`, per species |
| `prm_tend(jg)%ta_phy`                       | `tend.ta_phy`                   |
| `prm_tend(jg)%qtrc_phy(:,:,:,iqv)`          | `tend.qtrc_phy[qv]`, per species |
| `prm_tend(jg)%qtrc_vdf(:,:,:,iqv)`          | `tend.qtrc_vdf[qv]`, per species |
| `atm_energy(jg)%ein1`                       | `energy.ein1`                   |
| `vdf%atmo%diagnostics%km_ic`                | `tmx_atmo.diagnostics.km_ic`    |
| `vdf%sfc%new_states(tsfc_idx)`              | `tmx_sfc.new_states[tsfc_idx]`  |

Use the component name as spelled in the derived type, not the output name.
Species: `qv qc qi qr qs qg co2`, or `[all]` if all tracers are treated alike.
Other tracer-like arrays (`hfl_tracer`, `ddt_tracer_adv`, ...) are one field.

Pointers that are the same quantity may be given under either name
(`prm_field%ua` is `diag.u`). During the physics `prm_field%ta`, `%wa` and
`%qtrc_phy` are scratch copies in the memory of the old time level, always call
them `phys.ta`, `phys.wa` and `phys.qtrc_phy`. Outside the physics
`prm_field%ta` is `diag.temp`.

Inside `tmx`, `vdf%...%inputs%x` and some `diagnostics%x` are bound by name to
registered variables in `init_tmx` (`src/atm_phy_aes/mo_interface_aes_tmx.f90`).
Report those as the field they are bound to: look up the variable name in
`src/atm_phy_aes/mo_aes_phy_memory.f90` to find the component of `prm_field`.

## Output

Write JSON to the path given in your task, nothing else in the repository:

```json
{
  "<process id>": {
    "reads": {"prog.vn": "src/…/file.f90:123"},
    "writes": {"diag.vt": "src/…/file.f90:456"},
    "halos": [{"place": "src/…/file.f90:789", "fields": ["prog.vn"]}],
    "unsure": {"diag.x": "one sentence on what is unclear"}
  },
  "descriptions": {"diag.vt": "One or two plain lines."}
}
```

Give the line that shows the access itself, as deep in the call tree as you can.
Put accesses you could not settle in `reads` or `writes` and also in `unsure`.

`descriptions` has every field your processes write. Say what the quantity is,
where it lives if that matters (cell, edge, vertex, full or half level) and what
it is for, in one or two short sentences, at most 160 characters. Base it on the
code and its comments. Do not just repeat the long name, and do not guess: leave
a field out if the code does not tell you.

Reply with a short summary only: counts per process and anything surprising.

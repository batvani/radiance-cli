# Notes for Claude Code

The project is called `radiance-cli`, the command is `radiance`. It is one Python file, standard library only, that drives the radiance inference server through Docker.
Read TODO.md for open work.

**Follow STRATEGY.md.** Read its Vision section before you plan or change anything, and check each change against its
last two lines (when a change aligns, when to resist it). If a request goes against it, say so and ask first. Never
change the vision without being told to.

## Project rules

- Minimal. `chat` is a small tool: paste pictures and files, remember the context, delete it on exit.
- `run` remembers nothing. No command may store conversations or leave files that pile up.
- Never keep a full copy of the experts in RAM (`copyless-residents` was tried and removed on request).
- 4-bit models, 128K context, vision tower in VRAM are the defaults.
- Short, plain English in messages and docs.

## Layout

- `radiance`: the whole tool. Sections are marked `# ---- name`. The docstring is the `--help` text
- `install.sh`: installs or updates the command and its Tab completion, from the project folder or from the latest release
- `.github/workflows`: `tests.yml` runs the tests on each push, `release.yml` turns a tag into a release
- `tests/test_radiance.py`: the tests. `tests/fakebin/docker` and `tests/mock_server.py` stand in for Docker and the server
- `examples/qwen4-rx6800xt.yaml`: a working Qwen4 setup, kept on purpose as a reference. Do not remove it
- `tests/run_cli.py`: runs the real file with a pretend card, fixed RAM and a free port

Run `python3 -m unittest discover tests` after each change. `RADIANCE_BIN=/path/to/radiance` checks the generated
config with a real binary; a CPU-only build is enough. A new command goes in `parser()`, the docstring, the completion
script and the README table.

To release: set `VERSION`, commit, push `main`, wait for the tests, then `git tag -a vX.Y.Z --cleanup=verbatim -F NOTES`
and push only that tag. Its message becomes the release notes.

## How it works

- `setup()` picks the newest local `radiance` image, reads the model with the image's `rad-info`, reads VRAM from
  sysfs, writes `settings.json`, and renders the model's config file from it: one YAML per `.rad` file, see `config_file()`. Code never edits
  the YAML directly. The user may: `with_file_changes()` compares it with `written` in the settings and keeps the changes.
- `settings.json` holds facts (card, image, port, `pool-extra-mib`), `active` (the model's path) and `models`:
  `{path: {section: {key: value}}}`, only what was changed. `use` keeps every model's changes and moves `active`.
  Counts and learned placement are in one state folder per model, see `state()`.
- Never lose a user's settings. When the format of `settings.json` changes, `load()` converts the old one, with a test.
- `built_in()` works out every setting, `defaults()` puts the user's own defaults on top (`defaults` in `settings.json`,
  changed with `edit --default`, for all models; keys in `NO_DEFAULT` cannot be there), `effective()` puts the changes on top, `render()` writes that as YAML.
- `change()` is the only way to change a setting, for `config`, `edit` and edits of the file itself. Rules about
  what may be set go there.
- Nothing goes live unchecked: `check()` gives radiance a separate `candidate.yaml`, `apply()` saves only if it passes.
- Errors for the user are `raise Problem(...)`, printed by `main()`. `Refused` is a setting that cannot be used,
  `PoolTooSmall` makes `bring_up()` retry.
- `leftovers()` lists every place where files build up, for `clean` and `doctor`. A feature that leaves something behind
  adds it there. Nothing in use goes in it, and no Docker images: `image` manages those.
- `image install` and `image update` are the only commands that download an image. `pull_image()` pulls and `add_image()` gives
  it a `radiance:` name. The registry's name is removed again unless the user had it, or the image would fill the disk unseen.
  `images.json` has the id and source of each image, the last selected one at the end. It keeps the selected image and
  two `managed` ones to go back to; names the user made are never deleted.
- `kernels_in()` refuses an image without kernels for the card, before a running server is stopped. The image's `rad-info`
  decides; `card_target()` only names the card. If a new image does not start, `cmd_use()` brings the old one back.
- `update` replaces only `~/.local/bin/radiance`, never a copy of the project, after a checksum and a trial run.
- `image use` records the newest image as `seen-image`, so `say_newer()` stays quiet after a switch back on purpose.
- `connect` only prints settings for the user to paste, for every app in `APPS`. It never writes to another app's files
  (decided on purpose). `strata connect APP` is the reference for the formats.
- `size_pool()` sizes the pinned RAM for experts that do not fit beside a full context. Its 2400 MiB overhead is an
  estimate. If radiance says the pool is too small, `bring_up()` adds 1 GiB to `pool-extra-mib` and retries, up to three
  times. A `host-pool-mib` the user chose is never changed.
- `/stats` on the server gives uptime, requests, speed and where the experts are. `stats()` returns {} when it fails, and
  every line that needs it is then left out. `progress()` draws the replaceable line, only in a terminal.
- `start()` raises the whole log; `explain()` turns it into a reason and a fix for the user.
- The container carries the label `radiance.settings`, a hash of its image and config, so `status` knows when a restart is needed.
- `edit` opens the active model's config file itself and turns the differences into settings. `parse_yaml()` only reads the layout that
  `render()` writes.
- Paths inside the container: `/models` and `/config` (read-only), `/state` (writable).
- `forget()` calls `/reset_prefix_cache` after `run` and `chat`. It drops the whole server cache, not just that chat.

## Facts that cost time to find

- DFlash2 accepts draft depths 1, 3 and 7 only (depth + 1 is a power of two).
- One speed measurement is noisy: music or a system monitor moved results by about 10%.
- `tune` (testing speed settings one by one) was removed on request in 1.9.0. `clean` still finds its old `tune.json`.
- 8K prefill steps were much slower than 4K on the 6800 XT.
- Ctrl+V in `chat` is a readline macro that types `@clip@` and triggers completion. It needs GNU readline;
  Python builds that use libedit get a message instead.
- radiance starts `expert-stats.json` again at each server start, so `learn` only sees the last run. Use another
  `XDG_STATE_HOME` for a try-out on the real card, or the user's counts are lost.
- Docker creates a missing `-v` folder as root, which locked the user out of `~/.config/radiance`. `box_args()` makes the
  folders first, and `tests/fakebin/docker` fails on a missing one.
- The 2.13.0 image runs as user 65532, older ones as root. That user cannot write the state folder, so `box_args()` sets
  `--user 0:0`, and `tests/fakebin/docker` fails without it.
- A stream without `data: [DONE]` broke off; radiance always sends it.
- `gfx1030` is needed in the image: the published radiance image has no RDNA2 kernels.

## Measured

RX 6800 XT 16 GB, 32 GB of RAM, iq4r-s-v4 with DFlash2, image 2.10.1 (fork commit f7c4aab3):
ready in 11 s, about 80 to 102 tok/s writing, 2,670 to 2,820 tok/s reading, about 60% of drafts accepted.

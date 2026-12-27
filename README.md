# radiance-cli

An unofficial command-line tool that runs the [radiance](https://codeberg.org/StillDeadcode/radiance) inference
server from a Docker image, set up for **Qwen4-35B-A3B on one RX 6000 (RDNA2) card**.

It measures your card and model, works out what goes in VRAM and what goes in RAM, and writes the config for you.
Default setup: 128K context, pictures handled in VRAM, the large n-gram table read from the SSD.

```console
$ radiance start
$ radiance run "What is in this picture?" --image photo.png
$ radiance chat
```

## What you need

- Linux with Docker, and permission to use it (`docker ps` works without sudo)
- An RDNA2 card. Developed on an RX 6800 XT with 16 GB of VRAM and 32 GB of RAM; nothing else has been tried
- Python 3 (no extra packages)
- A local Docker image named `radiance` with RDNA2 kernels. The published image has none, so build it from
  [opengfx1030/radiance](https://github.com/opengfx1030/radiance): `docker/build.sh -t gfx1030`
- A Qwen4-35B-A3B `.rad` file somewhere under `~/Models`, ideally on an NVMe drive

Optional: `wl-clipboard` (or `xclip` on X11) to paste pictures into the chat, `poppler-utils` to read PDFs.

## Install

```sh
curl -fsSL https://raw.githubusercontent.com/batvani/radiance-cli/main/install.sh | sh
```

This installs the `radiance` command in `~/.local/bin` and Tab completion for bash. It needs no sudo. Run the same line
again to update. In a copy of this project, `./install.sh` installs that copy.

To remove it: `rm ~/.local/bin/radiance ~/.local/share/bash-completion/completions/radiance`

If you also have the original `radiance` program installed, the one that comes first in your `PATH` wins.

## Commands

| Command | What it does |
|---|---|
| `start`, `stop`, `restart` | Control the server. `start` shows what you got, `stop` how much VRAM and RAM it freed |
| `status`, `logs [-f]` | What the server is doing, its speed and memory, and whether it crashed; its log |
| `serve` | Run in this terminal until Ctrl+C |
| `run "question"` | One question, nothing is remembered. `--image FILE`, `--no-think` |
| `chat [FILE ...]` | Chat with pictures, PDFs, office and text files. Deleted when you leave |
| `connect [APP]` | Show the settings to paste into another app, such as Claude Code or Codex |
| `list`, `show [MODEL]`, `use [MODEL]` | Your models. Part of a name is enough. Every file, so every quant, has its own config |
| `config`, `config set KEY=VALUE`, `unset`, `reset`, `keys` | Settings. Values radiance refuses change nothing |
| `edit` | Open the config in your text editor (`$EDITOR`, or nano). It is checked when you close it. You can also change the file in `~/.config/radiance/` yourself: the next command checks it and keeps your changes |
| `edit --default` | Change the defaults, for all your models at once. A value you changed for one model stays. Delete a line to get the built-in value back |
| `bench [--runs N]` | Measure writing and reading speed. `--runs 2` measures twice in a row and shows both runs and the average |
| `learn` | Tune the model to your own use. Have a typical session first, with no restart or `bench` in between, then run it. It keeps the experts that session used most in VRAM, until you run it again |
| `clear [--yes]` | Go through everything that built up and ask before deleting each: files of models that are gone, temporary folders, stopped containers, old images, and the counts of the model in use |
| `doctor` | Look for BIOS, driver and memory problems, such as Resizable BAR, the RAM's XMP profile and the PCIe slot |
| `--config FILE.yaml [--check]` | The original program, run inside Docker |

Every command has `--help`. The dashboard is at `http://127.0.0.1:8000/`, the OpenAI-compatible API at
`http://127.0.0.1:8000/v1` with model name `qwen4`.

## Other apps

`radiance connect` lists the apps it knows: Claude Code, Codex CLI, OpenCode, Cline, oh-my-pi, pi, Hermes Agent and
OpenClaw. `radiance connect codex` prints the settings for one, filled in with your port and context size, and says which
file they go in. You paste them yourself; the tool writes nothing. These apps save conversations in their own way.

## Example config

[`examples/qwen4-rx6800xt.yaml`](examples/qwen4-rx6800xt.yaml) is the setup for Qwen4-35B-A3B on an RX 6800 XT, with
the reason for each choice. You do not need it to use the tool.

## Privacy

This tool never writes your questions, answers, pictures or files to disk. (Pages of a scanned PDF pass through a
temporary folder that is removed at once.) After `run` and `chat` it asks the server to drop its cache.

| Kept on disk | Content |
|---|---|
| `~/.config/radiance/` | Settings and the generated config |
| `~/.local/state/radiance/` | For each model, how often each expert was used. Numbers only |
| Docker's log | Times and token counts, at most 20 MB, removed by `radiance stop` |

## Security

- The server only listens on `127.0.0.1`, but has no password: any program on your computer can use it.
- The container uses the host network and runs without Docker's seccomp filter, which radiance needs for fast disk
  access. Models and settings are mounted
  read-only, only the statistics folder is writable. Still, do not treat it as a sandbox.
- Models from strangers can carry harmful instructions in their chat template. That matters most when you connect
  the server to a coding agent, so let the agent ask before it runs commands.

## Limits

- Automatic memory setup only knows Qwen4-35B-A3B and its fine-tunes. Run other models with `--config FILE.yaml`.
- It uses one card, the one with the most VRAM. On cards other than RDNA2, radiance picks the kernels itself; nobody
  has tried that yet.

## Problems

| Symptom | Do this |
|---|---|
| Does not start, mentions the pool | `radiance start` already retries with more RAM. If it still fails: `radiance config set max-num-seqs=1` |
| The desktop runs short of RAM | A smaller model file, or `radiance config set prefix-cache-mib=0` |
| Slower after opening a game or browser | They use VRAM. Close them, then `radiance restart` |
| Undo all changed settings | `radiance config reset`, then `radiance restart` |
| Ctrl+V does not paste in `chat` | Your Python lacks GNU readline. Use `/file`, or run it with `/usr/bin/python3` |

## Tests

```sh
python3 -m unittest discover tests
```

They use a stand-in for Docker and the server, so no card or model is needed. They take a little over a minute.

## License

[MIT](LICENSE). radiance itself is a separate project with its own license.

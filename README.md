# radiance-cli

An unofficial command-line tool that runs the [radiance](https://codeberg.org/StillDeadcode/radiance) inference
server from a Docker image, set up for **Qwen4-35B-A3B on one RX 6000 (RDNA2) card**.
That is the only model family it sets up by itself, and the only kind of card it was tried on.

It measures your card and model, works out what goes in VRAM and what goes in RAM, and writes the config for you.
Default setup: 128K context, pictures handled in VRAM, the large n-gram table read from the SSD.

![A terminal running radiance start, list and show with a Qwen4-35B-A3B model](assets/hero.png)

```console
$ radiance start
$ radiance run "What is in this picture?" --image photo.png
$ radiance chat
```

## What you need

- Linux with Docker, and permission to use it (`docker ps` works without sudo)
- An RDNA2 card with 16 GB of VRAM, and 32 GB of RAM. Other cards and sizes have not been tried
- Python 3.9 or newer (no extra packages)
- A Radiance Docker image with kernels for your card. You can install it with the CLI.
- A Qwen4-35B-A3B `.rad` file somewhere under `~/Models`, ideally on an NVMe drive. Others share them on
  [Hugging Face](https://huggingface.co/models?search=Qwen4-35B-A3B+radiance). A 4-bit one (IQ4R) with DFlash2 is a good start

Optional: `wl-clipboard` (or `xclip` on X11) to paste pictures into the chat, `poppler-utils` to read PDFs.

## Install

```sh
curl -fsSL https://github.com/batvani/radiance-cli/releases/latest/download/install.sh | sh
```

This installs the `radiance` command in `~/.local/bin` and Tab completion for bash. It needs no sudo. Run `radiance update` to update the installed command. It gets the latest [release](https://github.com/batvani/radiance-cli/releases) and checks its checksum. In a copy of this project, `./install.sh` installs that copy.

Install the official engine with `radiance image install` (defaults to `stilldeadcode/radiance:latest`).
For a different build, give a trusted Docker image name. For example, on an RDNA2 card:

```sh
radiance image install ghcr.io/opengfx1030/radiance:nightly
```

The CLI compares the image with your card after the download. If it has no kernels for the card, the CLI says so,
deletes the download and changes nothing.
You can install before you have a model. The first setup then checks the image with your model.
With a model already configured, installing or updating checks the config and restarts a running server.
If startup fails, the CLI tries to restart the previous image.

`radiance image update` pulls the same repository and tag again. A fixed tag stays fixed.
For older installs the CLI can infer the source from a single registry tag.
If the source is unclear, use `radiance image install IMAGE` once.
The CLI keeps two previous managed tags. Use `radiance image` to list them and
`radiance image use TAG` to roll back. Tags you created yourself stay.
The registry's name for the image is removed after each pull, unless you already had it, so old images do not pile up unseen.

To remove it, run `radiance stop`, then:

```sh
rm ~/.local/bin/radiance ~/.local/share/bash-completion/completions/radiance
rm -r ~/.config/radiance ~/.local/state/radiance    # your settings and what `learn` recorded
```

Your models and Docker images stay. `radiance image remove` deletes images, so use it first if you want them gone.

If you also have the original `radiance` program installed, the one that comes first in your `PATH` wins.

## Commands

| Command | What it does |
|---|---|
| `start`, `stop`, `restart` | Control the server. `start` shows what you got, `stop` how much VRAM and RAM it freed |
| `status`, `logs [-f]` | What the server is doing, its speed and memory, and whether it crashed; its log |
| `serve` | Run in this terminal until Ctrl+C |
| `run "question"` | One question, nothing is remembered. `--image FILE`, `--no-think`. Piped text goes along: `git diff \| radiance run "explain this"` |
| `chat [FILE ...]` | Chat with pictures, PDFs, office and text files. Deleted when you leave |
| `connect [APP]` | Show the settings to paste into another app, such as Claude Code or Codex |
| `list`, `show [MODEL]`, `use [MODEL]` | Your models. Part of a name is enough. Every file, so every quant, has its own config |
| `update` | Update the CLI and Bash completion from the latest GitHub release |
| `image install [IMAGE]` | Install the official engine or a specified Docker image and remember its source |
| `image update` | Pull the selected engine from its saved source |
| `image`, `image use [NAME]`, `image remove NAME` | Your radiance Docker images: list them, switch to the newest or the one you name, delete old ones. `start` and `status` tell you when there is a newer one |
| `config`, `config set KEY=VALUE`, `unset`, `reset`, `keys` | Settings. Values radiance refuses change nothing |
| `edit` | Open the config in your text editor (`$EDITOR`, or nano). It is checked when you close it. You can also change the file in `~/.config/radiance/` yourself: the next command checks it and keeps your changes |
| `edit --default` | Change the defaults, for all your models at once. A value you changed for one model stays. Delete a line to get the built-in value back |
| `bench [--runs N]` | Measure writing and reading speed. `--runs 2` measures twice in a row and shows both runs and the average |
| `learn` | Tune the model to your own use. Have a typical session first, with no restart or `bench` in between, then run it. It keeps the experts that session used most in VRAM, until you run it again. `learn --undo` forgets it |
| `clean [--yes]` | Go through the leftovers of this tool and ask before deleting each: files of models that are gone, temporary folders and stopped containers. Nothing in use, and no images |
| `doctor` | Check that Docker, an image and a model are there, and look for BIOS, driver and memory problems, such as Resizable BAR, the RAM's XMP profile and the PCIe slot |
| `--config FILE.yaml [--check]` | The original program, run inside Docker |

Every command has `--help`, and every option of a command has a short form, such as `-r` for `--runs`. The dashboard is at `http://127.0.0.1:8000/`, the OpenAI-compatible API at
`http://127.0.0.1:8000/v1` with model name `qwen4`.

## Other apps

`radiance connect` lists the apps it knows: Claude Code, Codex CLI, OpenCode, Cline, oh-my-pi, pi, Hermes Agent and
OpenClaw. `radiance connect codex` prints the settings for one, filled in with your port and context size, and says which
file they go in. You paste them yourself; the tool writes nothing. These apps save conversations in their own way.

## Privacy

This tool never writes your questions, answers, pictures or files to disk. (Pages of a scanned PDF pass through a
temporary folder that is removed at once.) After `run` and `chat` it asks the server to drop its cache.
Your shell may keep what you type after `radiance run` in its own history; `chat` avoids that.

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

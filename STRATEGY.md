# radiance-cli Strategy

## Vision

<!-- vision: author-approved 2026-12-23 -->

`radiance-cli` exists so that the radiance LLM engine is easy to use.
It is a simple command-line tool for one person running a model on their own PC.
It owns exactly one thing: the commands between that person and the engine.

### The tool does the setup

It looks at the machine and the model, works out the settings and writes the config.
Nobody has to edit YAML to get started.
It is not tied to one model: a model is supported when the tool can work out its settings from the machine and the file.
Anything it cannot work out still runs with the user's own config file.
Context size and other trade-offs are settings the user can change, and the tool does not quietly lower them for speed.
A setting that does not work is refused, and the old one stays.
Each model has its own config, and switching models never overwrites or resets another model's settings.

### Chats are not saved

No command saves questions, answers, pictures or files, not even on request.
`run` remembers nothing, and `chat` is deleted when you leave.
Numbers that help with speed may be kept, as long as they stay on this computer.

### Nothing builds up

The tool knows every place where its own files and leftovers can build up.
One command checks all of those places and cleans them up.
A new feature that leaves something behind adds it to that command.

### It connects other apps

The tool shows how to connect other apps, such as Claude Code or Codex, to the local server.
It prints the exact settings to paste and names the file they go in.
It never changes another app's files.

### It stays simple

The tool is one Python file, and copying it is the whole install.
It needs no Python packages, not even for a nicer chat.
Each command does one clear thing, and messages are short and in plain English.

### Scope

It can download engine images only when the user runs `image install` or `image update`.
It is not an engine, a general downloader, a chat history, a background helper or a server for other devices.
The server is reachable only from the same computer.

A change aligns when it makes radiance easier to use on your own PC and keeps the tool simple.
A change should be resisted when it saves chats, needs a Python package, leaves files that no command cleans up, opens the server to other devices, downloads models or pulls images outside those two commands, runs in the background to watch the PC, or makes the user do work the tool could do.

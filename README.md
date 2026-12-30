<img src="ui/icon.svg" width="72" alt="">

# Hearth

A desktop coding agent for Windows that runs on your own local models, through [Ollama](https://ollama.com) or
[LM Studio](https://lmstudio.ai). It reads and edits your project, runs commands, searches the web, and asks before it
does anything that matters.

![A demo session: Hearth fixed a test and shows the page it made](docs/main.png)

## Features

- **Local models.** Hearth finds what you have installed and shows the size, tool and image support, and how much of a
  model sits on the graphics card.
- **Get models.** Search Hugging Face and Ollama's library, see which version fits your card, and download with live
  progress.
- **Files in the chat.** New files appear as cards you can preview, download or open. Drop files in to share them.
- **Permissions.** Allow something once, for the session, or always in one project. There are Manual, Accept edits, Plan and
  Bypass permissions modes.
- **Internet.** Web search and page reading, with a switch for how often it asks.
- **Works with Claude Code files.** `CLAUDE.md`, plugins, skills, commands, agents, hooks, MCP servers and permission rules
  are read from where Claude Code keeps them.
- **Keeps going.** When the context fills up, a reply breaks off or the model stops halfway, Hearth summarizes, tries again or
  asks it to carry on, so you do not have to type "continue".
- **Made for small context sizes.** A usage meter, automatic summaries, limits on tool output, and stricter guidance for
  smaller models.

![A demo session: Hearth asks before it changes a file](docs/permission.png)

## Install

You need Windows 10 or 11 and [Ollama](https://ollama.com/download) or LM Studio. For the model's shell commands you also
need [Git for Windows](https://git-scm.com/download/win).

1. Download `Hearth-windows.zip` from the [latest release](https://github.com/MochiBoy9/hearth/releases/latest).
2. Right-click it, choose **Extract All**, and open the `Hearth` folder.
3. Double-click `install.cmd`. Windows may warn that the publisher is unknown, because Hearth is not code-signed.

This installs Hearth for your user and adds Start menu and desktop shortcuts. Uninstall it from Windows Settings like any
other app.

### Updates

Hearth looks for a new release when it starts and twice a day. When there is one, a button appears at the bottom left. Click
it to download the update, check it and restart. Your conversations and settings stay. You can switch the checks off under
**Customize > Updates**. Versions before 2.1.0 cannot update themselves, so install a newer one over them once.

### Build it yourself

With [Python](https://www.python.org/downloads/) installed:

```powershell
powershell -ExecutionPolicy Bypass -File build.ps1
powershell -ExecutionPolicy Bypass -File dist\Hearth\install.ps1
```

To run it without building:

```powershell
pip install -r requirements.txt
python hearth.py
```

`python hearth.py -p "question"` answers once in the terminal, and `python hearth.py --list` shows the models it can see.

## Choosing a model

Hearth needs a model that supports tools. On a 16 GB card, Qwen3.8 27B in a 3-bit version is a good start: it ran at about
47 tokens per second with 40K context on an RTX 5070 Ti. If a model does not fit on the card completely it becomes several
times slower, so pick a smaller context first and a smaller model second.

## Safety and privacy

- Your files, conversations and models stay on your computer.
- Web searches go to [Parallel](https://parallel.ai), a free service that needs no account. It sees the search words. Model
  searches go to Hugging Face and Ollama. The update check goes to GitHub.
- Pages from search results or your own messages open directly. Hearth asks about any other address, because a web page
  could trick a model into putting private text into one.
- HTML previews run in a sandbox without access to Hearth or the internet.
- Hooks and MCP servers are off until you switch them on, and switch off again if their definition changes.
- A project can add its own ask and deny rules. Its allow rules are ignored.
- **Hearth is not a sandbox.** A command you allow can do anything you can do. Local models make mistakes, so read what
  they want to run.

## Not included yet

MCP sign-in (OAuth) and old SSE servers, parallel or background agents, editor integration, and downloading models through
LM Studio. LM Studio support has only been tested against a simulated server.

## Development

| File | What it does |
|---|---|
| `hearth.py` | Start-up and the local server behind the window |
| `desktop.py` | The native window |
| `ui/` | The interface, plain HTML, CSS and JavaScript |
| `engine.py` | The agent loop, permissions, context and sessions |
| `tools.py` | Built-in tools |
| `models.py`, `catalog.json` | Model search and downloads, recommended models |
| `providers.py` | Ollama and LM Studio |
| `updates.py`, `update.ps1` | Finding and installing new versions |
| `extensions.py`, `mcp_client.py` | Claude Code files, hooks and MCP servers |

Run the tests with `python -m unittest`. They use a scripted model, so no graphics card or internet is needed. See
[CONTRIBUTING.md](CONTRIBUTING.md) for how to help.

### Publishing a version

Raise `VERSION` in `updates.py` and merge it to `main`. GitHub then tests it, builds it, tries the update on a real Windows
machine and publishes the release. Every installed copy from 2.1.0 on finds it from there. Merges that leave `VERSION` alone
publish nothing.

## License

[MIT](LICENSE). Hearth is an independent project. It is not made, endorsed or supported by Anthropic, Ollama or LM Studio.

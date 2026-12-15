# Claude Code – CodeCrafters Challenge

A Python implementation of a terminal-based AI coding agent built for the CodeCrafters [Build your own Claude Code](https://app.codecrafters.io/courses/claude-code/overview) challenge.

The agent connects to LLMs via [OpenRouter](https://openrouter.ai/) using the OpenAI Python SDK and equips the model with local file operations, shell execution, reusable skills, and code intelligence powered by the [Language Server Protocol (LSP)](https://microsoft.github.io/language-server-protocol/).

## Features

### LLM Integration
- **OpenRouter via OpenAI SDK:** Communicates with OpenRouter's OpenAI-compatible chat completions endpoint [https://openrouter.ai/api/v1](https://openrouter.ai/api/v1).
- **Configurable Models:** Switch models via environment variables without modifying source code.
- **Stateful Agent Loop:** Preserves message history and tool call outputs across multi-turn reasoning steps.

### Available Tools

| Tool | Description |
|---|---|
| `Read` | Reads file contents from the local workspace. |
| `Write` | Creates new files or overwrites existing files with updated content. |
| `Bash` | Executes shell commands in the local environment and returns stdout/stderr. |
| `Skill` | Discovers, loads, and executes specialized prompt skills. |
| `LSP` | Queries an attached language server for symbol navigation and diagnostics. |

### Language Server Protocol (LSP)
- **Go to Definition (`goToDefinition`):** Resolves the file and position where a symbol is defined.
- **Find References (`findReferences`):** Locates all usages of a symbol across the project.
- **Document Synchronization:** Keeps the language server updated via `textDocument/didOpen` and `textDocument/didChange` notifications as files are read or modified.
- **Diagnostics:** Captures `textDocument/publishDiagnostics` feedback from the language server and surfaces type or syntax errors back to the LLM.

### Agent Workflow

1. **Prompt Ingestion:** Accepts a task prompt from the CLI.
2. **Model Inference:** Sends the system instructions, conversation history, and tool schemas to the LLM.
3. **Tool Dispatch:** Parses any `tool_calls` returned by the model and executes them locally (`Read`, `Write`, `Bash`, `Skill`, or `LSP`).
4. **Feedback Loop:** Appends tool outputs (and any updated LSP diagnostics) to the conversation history and queries the model again.
5. **Completion:** Repeats until the LLM returns a final natural-language response with no pending tool calls.

## Tech Stack

- **Language:** Python 3
- **LLM Client:** OpenAI Python SDK
- **Model Gateway:** [OpenRouter API](https://openrouter.ai/)
- **Code Intelligence:** [Language Server Protocol (LSP)](https://microsoft.github.io/language-server-protocol/)

## Setup

### Prerequisites

- Python 3.10+
- An [OpenRouter API key](https://openrouter.ai/settings/keys)
- A compatible language server installed locally for your target language (for example, `pyright` or `python-lsp-server` for Python)

### 1. Clone the repository

```bash
git clone https://github.com/Deeptanshu-ray/claude-code.git
cd claude-code
```

### 2. Install dependencies

Using `pip`:

```bash
python -m pip install openai
```

### 3. Configure environment variables

Browse available model IDs on the [OpenRouter Models](https://openrouter.ai/models) page (for example, `anthropic/claude-sonnet-4.5` or `openai/gpt-4o-mini`).

| Variable | Required | Description | Example |
|---|---|---|---|
| `OPENROUTER_API_KEY` | Yes | Your OpenRouter API secret key | `sk-or-v1-...` |
| `OPENROUTER_BASE_URL` | No | OpenRouter OpenAI-compatible endpoint | [https://openrouter.ai/api/v1](https://openrouter.ai/api/v1) |
| `OPENROUTER_MODEL` | No | Target model identifier | `anthropic/claude-sonnet-4.5` |

**Linux / macOS (`bash` / `zsh`):**

```bash
export OPENROUTER_API_KEY="your_api_key"
export OPENROUTER_BASE_URL="https://openrouter.ai/api/v1"
export OPENROUTER_MODEL="anthropic/claude-sonnet-4.5"
```

**Windows (PowerShell):**

```powershell
$env:OPENROUTER_API_KEY="your_api_key"
$env:OPENROUTER_BASE_URL="https://openrouter.ai/api/v1"
$env:OPENROUTER_MODEL="anthropic/claude-sonnet-4.5"
```

## Usage & Examples


### Example 1: Reading and Summarizing Code

```bash
python app/main.py -p "Read app/main.py and summarize how tool calls are dispatched."
```

**Sample Execution Flow:**

```text
[Tool Call] Read(file_path="app/main.py")
[Tool Result] <contents of app/main.py>
[Assistant] Tool calls are parsed from `message.tool_calls` in a loop, routed by function name to local handlers (`Read`, `Write`, `Bash`, `Skill`, `LSP`), and appended to `messages` with `role: "tool"` until the model responds without tool calls.
```

### Example 2: Writing a File and Running Tests

```bash
python app/main.py -p "Create a greet(name) helper in utils.py and verify it works using pytest."
```

**Sample Execution Flow:**

```text
[Tool Call] Write(file_path="utils.py", content="def greet(name: str) -> str:\n    return f'Hello, {name}!'\n")
[Tool Call] Write(file_path="test_utils.py", content="from utils import greet\n\ndef test_greet():\n    assert greet('World') == 'Hello, World!'\n")
[Tool Call] Bash(command="pytest test_utils.py")
[Tool Result] 1 passed in 0.03s
[Assistant] Created `utils.py` with `greet(name)` and verified it with `pytest`.
```

### Example 3: LSP-Assisted Symbol Navigation & Refactoring

```bash
python app/main.py -p "Find all references to `parse_config` and update its callers to pass `strict=True`."
```

**Sample Execution Flow:**

```text
[Tool Call] LSP(operation="findReferences", filePath="src/config.py", line=14, character=5)
[Tool Result] Found 2 references: src/cli.py:28, src/server.py:42
[Tool Call] Read(file_path="src/cli.py")
[Tool Call] Read(file_path="src/server.py")
[Tool Call] Write(file_path="src/cli.py", ...)
[Tool Call] Write(file_path="src/server.py", ...)
[LSP Diagnostics] src/cli.py: 0 errors | src/server.py: 0 errors
[Assistant] Updated `parse_config` and all 2 call sites across `src/cli.py` and `src/server.py` with zero LSP diagnostics.
```

## Security

- **Protect Credentials:** Do not commit `.env` files, API keys, or tokens to version control.
- **Sandboxed Execution:** The `Bash` tool executes shell commands directly with your user permissions. Run the agent inside a container, VM, or isolated working directory when testing untrusted prompts.
- **Review Changes:** Inspect diffs (`git diff`) and generated commands before applying changes to critical repositories.

## Acknowledgements

Built as part of the [Build your own Claude Code](https://app.codecrafters.io/courses/claude-code/overview) challenge on [CodeCrafters](https://codecrafters.io/), exploring agentic tool-calling loops, shell/file automation, and LSP-backed code intelligence.

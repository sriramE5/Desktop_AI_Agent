#!/usr/bin/env python3
"""
Desktop Natural-Language Agent — single-file starter (robust)

Features included:
 - Flexible tool signatures (tolerant to planner arg-name variations)
 - create_folder / create_file / append_file / open_app / open_url / web_search / run_command / open_vscode
 - Optional GUI tools (pyautogui) if available and not --no-gui
 - Strict planner system prompt (asks LLM to emit only JSON plans)
 - Robust handling of Ollama/OpenAI response shapes
 - Risk detection + human confirmation by default (disable with --yes)
 - Helpful debug messages when tool args mismatch
"""

from __future__ import annotations

import argparse
import getpass
import inspect
import json
import os
import re
import shlex
import subprocess
import sys
import time
import webbrowser
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

import requests
from pydantic import BaseModel, Field

# -------------------
# CLI / Config
# -------------------
parser = argparse.ArgumentParser(description="Desktop Natural-Language Agent")
parser.add_argument("--llm", choices=["ollama", "openai"], default="ollama")
parser.add_argument("--ollama-url", default="http://localhost:11434")
parser.add_argument("--ollama-model", default="llama3.2")
parser.add_argument("--openai-model", default="gpt-4o-mini")
parser.add_argument("--yes", action="store_true", help="Auto-approve all steps (dangerous)")
parser.add_argument("--dry-run", action="store_true", help="Plan-only mode; do not execute steps")
parser.add_argument("--no-gui", action="store_true", help="Disable GUI automation (pyautogui) even if installed")
parser.add_argument("--verbose", action="store_true", help="Verbose logging")
args = parser.parse_args(args=None if sys.argv[1:] else [])

IS_WINDOWS = os.name == "nt"
HOME = os.path.expanduser("~")
DESKTOP = os.path.join(HOME, "Desktop") if HOME else os.path.expanduser("~/Desktop")

RISKY_KEYWORDS = [
    "purchase", "buy", "checkout", "order", "delete", "remove", "format", "shutdown",
    "transfer", "payment", "password", "login", "credential", "upload", "post"
]

SAFE_APPS_WINDOWS = {
    "chrome": r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    "edge": r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "vscode": r"C:\Users\%USERNAME%\AppData\Local\Programs\Microsoft VS Code\Code.exe",
    "notepad": "notepad.exe",
    "powershell": "powershell.exe",
}

# -------------------
# Utilities
# -------------------
def expand_env(path: str) -> str:
    if not path:
        return path
    return os.path.expandvars(path)

def expand_path(p: str) -> str:
    if not p:
        return p
    p = p.replace("~", HOME)
    p = expand_env(p)
    # convenience: "desktop/ram" -> Desktop path if relative and mentions desktop
    if p.lower().startswith("desktop/") or p.lower().startswith("desktop\\"):
        p = os.path.join(DESKTOP, p.split("/", 1)[1] if "/" in p else p.split("\\",1)[1])
    return os.path.abspath(os.path.expanduser(p))

def is_probable_python_code(text: str) -> bool:
    if not text:
        return False
    heuristics = ["def ", "import ", "print(", "if __name__ == '__main__'", "class "]
    return any(h in text for h in heuristics)

def debug_print(*args_, **kwargs_):
    if args.verbose:
        print("[debug]", *args_, **kwargs_)

# -------------------
# Tool infra
# -------------------
@dataclass
class ToolResult:
    ok: bool
    output: str = ""
    data: Any = None

tool_registry: Dict[str, Callable[..., ToolResult]] = {}

def tool(name: str):
    def decorator(fn: Callable[..., ToolResult]):
        tool_registry[name] = fn
        return fn
    return decorator

# -------------------
# Tools
# -------------------
@tool("create_file")
def create_file(path: Optional[str] = None,
                content: Optional[str] = None,
                text: Optional[str] = None,
                body: Optional[str] = None,
                filename: Optional[str] = None) -> ToolResult:
    """Create or overwrite a file; accepts multiple arg names for content/path."""
    try:
        path = path or filename
        if not path:
            return ToolResult(False, "No path provided for create_file")
        path = expand_path(path)
        data = content if content is not None else text if text is not None else body if body is not None else ""
        # Add extension heuristics
        base, ext = os.path.splitext(path)
        if ext == "":
            if is_probable_python_code(data):
                path = base + ".py"
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(data)
        return ToolResult(True, f"Wrote {path}")
    except Exception as e:
        return ToolResult(False, f"Failed to write {path}: {e}")

@tool("append_file")
def append_file(path: str, content: str) -> ToolResult:
    try:
        path = expand_path(path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(content)
        return ToolResult(True, f"Appended to {path}")
    except Exception as e:
        return ToolResult(False, f"Failed to append {path}: {e}")

@tool("create_folder")
def create_folder(path: str) -> ToolResult:
    try:
        path = expand_path(path)
        os.makedirs(path, exist_ok=True)
        return ToolResult(True, f"Created folder {path}")
    except Exception as e:
        return ToolResult(False, f"Failed to create folder {path}: {e}")

@tool("open_app")
def open_app(app: Optional[str] = None, path: Optional[str] = None, name: Optional[str] = None) -> ToolResult:
    """Open an application by friendly name or path. Accepts app/path/name."""
    try:
        target = path or app or name
        if not target:
            return ToolResult(False, "No application specified for open_app")
        if IS_WINDOWS and isinstance(target, str) and target.lower() in SAFE_APPS_WINDOWS:
            exe = expand_env(SAFE_APPS_WINDOWS[target.lower()])
            proc = subprocess.Popen(exe, shell=False)
            return ToolResult(True, f"Launched {target} (pid={getattr(proc, 'pid', 'n/a')})")
        # If it's a common shell command (like "code" or "notepad"), allow it
        try:
            proc = subprocess.Popen(target if isinstance(target, list) else shlex.split(target), shell=False)
        except Exception:
            # fallback to shell True (allows commands like "code .")
            proc = subprocess.Popen(target, shell=True)
        return ToolResult(True, f"Launched {target} (pid={getattr(proc, 'pid', 'n/a')})")
    except Exception as e:
        return ToolResult(False, f"Failed to open {target}: {e}")

@tool("open_url")
def open_url(url: str) -> ToolResult:
    try:
        if not re.match(r"^https?://", url):
            url = "https://" + url
        webbrowser.open(url)
        return ToolResult(True, f"Opened {url}")
    except Exception as e:
        return ToolResult(False, f"Failed to open URL {url}: {e}")

@tool("web_search")
def web_search(query: str) -> ToolResult:
    try:
        q = requests.utils.quote(query)
        webbrowser.open(f"https://www.google.com/search?q={q}")
        return ToolResult(True, f"Searching the web for: {query}")
    except Exception as e:
        return ToolResult(False, f"Search failed: {e}")

@tool("run_command")
def run_command(command: str, cwd: Optional[str] = None) -> ToolResult:
    try:
        result = subprocess.run(command, capture_output=True, text=True, shell=True, cwd=cwd)
        out = (result.stdout or "") + (result.stderr or "")
        ok = result.returncode == 0
        return ToolResult(ok, out.strip())
    except Exception as e:
        return ToolResult(False, f"Command failed: {e}")

@tool("open_vscode")
def open_vscode(path: Optional[str] = None, dir_path: Optional[str] = None) -> ToolResult:
    try:
        target = dir_path or path or "."
        target = expand_path(target)
        cmd = "code" if not IS_WINDOWS else expand_env(SAFE_APPS_WINDOWS.get("vscode", "code"))
        try:
            proc = subprocess.Popen([cmd, target], shell=False)
        except Exception:
            proc = subprocess.Popen(f"{cmd} \"{target}\"", shell=True)
        return ToolResult(True, f"Opened VS Code at {target} (pid={getattr(proc, 'pid', 'n/a')})")
    except Exception as e:
        return ToolResult(False, f"Failed to open VS Code: {e}")

# Optional GUI tools
if not args.no_gui:
    try:
        import pyautogui  # type: ignore
        pyautogui.FAILSAFE = True

        @tool("type_text")
        def type_text(text: str) -> ToolResult:
            try:
                pyautogui.typewrite(text, interval=0.01)
                return ToolResult(True, f"Typed {len(text)} characters")
            except Exception as e:
                return ToolResult(False, f"Failed to type: {e}")

        @tool("press_keys")
        def press_keys(keys: str) -> ToolResult:
            try:
                combo = [k.strip() for k in keys.split("+")]
                pyautogui.hotkey(*combo)
                return ToolResult(True, f"Pressed {keys}")
            except Exception as e:
                return ToolResult(False, f"Failed hotkey {keys}: {e}")
    except Exception:
        debug_print("pyautogui not available or disabled; GUI tools skipped")

# -------------------
# Planner schema & prompt
# -------------------
class Step(BaseModel):
    tool: str = Field(description="Name of the tool to call from the registry")
    args: Dict[str, Any] = Field(default_factory=dict)
    description: str = Field(description="Human-readable explanation of the step")
    risky: bool = Field(default=False, description="True if this step may be risky or irreversible")

class Plan(BaseModel):
    objective: str
    steps: List[Step]

TOOL_DOCS = {name: (fn.__doc__ or "") for name, fn in tool_registry.items()}

SYSTEM_PROMPT = f"""
You are a planning assistant that converts a user's natural-language goal into an ordered JSON plan.
Return ONLY a single JSON object (no explanations, no markdown, no extra text).
Schema:
{{
  "objective": string,
  "steps": [
    {{"tool": string, "args": object, "description": string, "risky": boolean}}, ...
  ]
}}

Available tools (call exactly by name):
{json.dumps(TOOL_DOCS, indent=2)}

Rules for the planner (very important):
- Use "create_folder" when the user asks for a directory.
- Use "create_file" with args {{ "path": "...", "content": "..." }} to create files. Accept content under keys 'content', 'text', or 'body'.
- If creating Python code and no extension is given, prefer the .py extension.
- Use "open_url" to open websites; use "web_search" to open browser search results.
- Do NOT perform purchases or checkout steps automatically. For Amazon/product purchases: open Amazon with open_url(\"https://www.amazon.in\"), perform a web_search, and mark any checkout/payment step as risky=true; stop before finalizing purchases.
- Do NOT invent extra steps (e.g., opening IDEs) unless the user explicitly asked for them.
- Mark risky=true for any step that involves money, credentials, deletion, uploading sensitive files, or system-level destructive changes.
- Output must be valid JSON parseable into the schema above and must refer only to the available tool names.
"""

# -------------------
# LLM calls (ollama/openai)
# -------------------
def call_ollama(prompt: str, model: str) -> str:
    """
    Calls Ollama /api/chat (stream disabled). Returns textual assistant content robustly across response shapes.
    """
    url = args.ollama_url.rstrip("/") + "/api/chat"
    body = {
        "model": model,
        "stream": False,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt}
        ],
    }
    resp = requests.post(url, json=body, timeout=120)
    resp.raise_for_status()
    # robust extraction
    try:
        data = resp.json()
    except Exception:
        return resp.text
    # 1) {"message": {"content": "..."}}
    if isinstance(data, dict):
        if "message" in data and isinstance(data["message"], dict) and "content" in data["message"]:
            return data["message"]["content"]
        if "response" in data and isinstance(data["response"], str):
            return data["response"]
        if "choices" in data and isinstance(data["choices"], list) and data["choices"]:
            ch = data["choices"][0]
            if isinstance(ch, dict):
                if "message" in ch and isinstance(ch["message"], dict) and "content" in ch["message"]:
                    return ch["message"]["content"]
                if "text" in ch and isinstance(ch["text"], str):
                    return ch["text"]
    # fallback to stringification
    return json.dumps(data)

def call_openai(prompt: str, model: str) -> str:
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY not set for OpenAI calls")
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    body = {
        "model": model,
        "messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": prompt}],
        "temperature": 0.2,
    }
    resp = requests.post("https://api.openai.com/v1/chat/completions", headers=headers, json=body, timeout=120)
    resp.raise_for_status()
    data = resp.json()
    # expect data["choices"][0]["message"]["content"]
    try:
        return data["choices"][0]["message"]["content"]
    except Exception:
        return json.dumps(data)

def make_plan(user_prompt: str) -> Plan:
    raw = call_openai(user_prompt, args.openai_model) if args.llm == "openai" else call_ollama(user_prompt, args.ollama_model)
    debug_print("raw LLM output:", raw[:1000].replace("\n", " ") if raw else "<empty>")
    # try direct parse first, then try to extract JSON block
    try:
        try:
            j = json.loads(raw.strip())
        except json.JSONDecodeError:
            # try extracting the first JSON object-like block
            m = re.search(r"\{[\s\S]*\}", raw)
            if m:
                j = json.loads(m.group(0))
            else:
                raise
        plan = Plan(**j)
        return plan
    except Exception as e:
        debug_print("Plan parsing failed:", str(e))
        # fallback safe plan: web_search
        fallback = Plan(objective=user_prompt, steps=[
            Step(tool="web_search", args={"query": user_prompt}, description="Fallback web search", risky=False)
        ])
        return fallback

# -------------------
# Executor
# -------------------
def is_risky_step(step: Step) -> bool:
    if step.risky:
        return True
    joined = (step.description or "") + " " + json.dumps(step.args or {})
    return any(k in joined.lower() for k in RISKY_KEYWORDS)

def confirm(prompt_text: str) -> bool:
    if args.yes:
        return True
    try:
        ans = input(f"[confirm] {prompt_text} [y/N]: ").strip().lower()
        return ans in ("y", "yes")
    except Exception:
        return False

def execute_plan(plan: Plan) -> None:
    print("\n=== PLAN ===")
    try:
        print(json.dumps(plan.model_dump(), indent=2, ensure_ascii=False))
    except Exception:
        print(str(plan))

    if args.dry_run and not args.yes:
        print("[dry-run] Execution skipped.")
        return

    for i, step in enumerate(plan.steps, start=1):
        risky = is_risky_step(step)
        title = f"Step {i}: {step.tool} — {step.description}"
        if risky and not confirm(title + " (marked risky)"):
            print(f"[skip] {title}")
            continue
        fn = tool_registry.get(step.tool)
        if not fn:
            print(f"[error] Unknown tool: {step.tool}. Skipping.")
            continue
        try:
            # Ensure args is a dict
            args_dict = step.args or {}
            if not isinstance(args_dict, dict):
                print(f"[warn] step.args not a dict; converting to dict with single key 'arg': {args_dict}")
                args_dict = {"arg": args_dict}
            # Call the tool
            debug_print(f"Calling tool {step.tool} with args {args_dict}")
            res = fn(**args_dict)
            if not isinstance(res, ToolResult):
                # allow older tools which might return tuple or bool
                print(f"[warn] tool {step.tool} returned unexpected type; printing raw result")
                print(res)
                continue
            status = "ok" if res.ok else "fail"
            print(f"[{status}] {res.output}")
        except TypeError as te:
            # Show expected signature to help troubleshooting
            sig = ""
            try:
                sig = str(inspect.signature(fn))
            except Exception:
                sig = "<signature unavailable>"
            print(f"[error] Bad args for {step.tool}: {te}. args provided: {step.args}. expected: {sig}")
        except Exception as e:
            print(f"[error] Exception in {step.tool}: {e}")

# -------------------
# REPL
# -------------------
def repl():
    print("Desktop NL Agent ready. Type natural instructions. Type 'exit' to quit.\n")
    while True:
        try:
            user = input(">> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nBye!")
            break
        if not user:
            continue
        if user.lower() in ("exit", "quit"):
            print("Bye!")
            break
        plan = make_plan(user)
        execute_plan(plan)

if __name__ == "__main__":
    repl()

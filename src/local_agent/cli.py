from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.table import Table

from .agent import LocalAgent
from .config import AgentConfig
from .fixtures import seed_sandbox
from .history import HistoryStore
from .recipes import list_recipes, load_recipe

console = Console()


def _format_action_cols(tool_name: str, args: dict[str, Any]) -> tuple[str, str]:
    if tool_name == "move_or_rename":
        return str(args.get("source", "")), str(args.get("destination", ""))
    if tool_name == "create_dir":
        return str(args.get("path", "")), "(new folder)"
    if tool_name == "trash_file":
        return str(args.get("path", "")), "(Recycle Bin)"
    if tool_name == "write_text_file":
        chars = len(str(args.get("content", "")))
        mode = "overwrite" if args.get("overwrite") else "new file"
        return str(args.get("path", "")), f"({mode}, {chars} chars)"
    if tool_name == "write_clipboard":
        chars = len(str(args.get("text", "")))
        return "(Windows clipboard)", f"copy {chars} chars"
    if tool_name == "open_path":
        how = "reveal in Explorer" if args.get("reveal_in_explorer") else "open in default app"
        return str(args.get("path", "")), f"({how})"
    return json.dumps(args), ""


def _confirm_batch(calls: list[tuple[str, dict[str, Any]]]) -> list[bool]:
    table = Table(
        title=f"[yellow]Proposed File Actions ({len(calls)})[/yellow]",
        border_style="yellow",
    )
    table.add_column("#", justify="right", style="dim")
    table.add_column("Action", style="bold")
    table.add_column("Source / Path")
    table.add_column("Destination / Effect")

    for idx, (tool_name, args) in enumerate(calls, start=1):
        src_col, dst_col = _format_action_cols(tool_name, args)
        table.add_row(str(idx), tool_name, src_col, dst_col)

    console.print(table)
    if len(calls) == 1:
        ok = Confirm.ask("Allow this action?", default=False)
        return [ok]

    choice = Prompt.ask(
        f"Approve all {len(calls)} actions? ([bold]y[/bold]=all / [bold]n[/bold]=cancel / [bold]s[/bold]=step-by-step)",
        choices=["y", "n", "s"],
        default="n",
    )
    if choice == "y":
        return [True] * len(calls)
    if choice == "n":
        return [False] * len(calls)

    decisions: list[bool] = []
    for idx, (tool_name, args) in enumerate(calls, start=1):
        src_col, dst_col = _format_action_cols(tool_name, args)
        ok = Confirm.ask(f"  [{idx}/{len(calls)}] {tool_name}: {src_col} -> {dst_col}?", default=False)
        decisions.append(ok)
    return decisions


def _handle_undo(history_path: Path, *, dry_run: bool, auto_yes: bool) -> None:
    store = HistoryStore(history_path)
    last = store.peek_last()
    if not last:
        console.print("[yellow]No recorded runs found to undo.[/yellow]")
        return

    ops = last.get("operations", [])
    table = Table(
        title=f"[cyan]Last Recorded Run ({last.get('timestamp')}) — {len(ops)} ops[/cyan]",
        border_style="cyan",
    )
    table.add_column("#", justify="right", style="dim")
    table.add_column("Recorded Action", style="bold")
    table.add_column("Details")
    for idx, op in enumerate(ops, start=1):
        if op.get("action") == "move_or_rename":
            detail = f"{op.get('destination')}  ->  {op.get('source')}"
        else:
            detail = str(op.get("path", ""))
        table.add_row(str(idx), str(op.get("action")), detail)

    console.print(table)
    if last.get("prompt"):
        console.print(f"[dim]Prompt:[/dim] {last['prompt']}")

    if not dry_run and not auto_yes:
        if not Confirm.ask("Revert this run?", default=False):
            console.print("[yellow]Undo cancelled.[/yellow]")
            return

    res = store.undo_last(dry_run=dry_run)
    console.print(
        f"[green]Undo {'preview' if dry_run else 'complete'}:[/green] "
        f"{len(res.get('reverted', []))} step(s) {'planned' if dry_run else 'reverted'}."
    )
    for w in res.get("warnings", []):
        console.print(f"  [yellow]Warning:[/yellow] {w}")


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="local-agent",
        description="Safe local file-management & Windows UI inspection assistant.",
    )
    parser.add_argument(
        "prompt",
        nargs="?",
        help="Single-shot instruction to run (omit for interactive mode).",
    )
    parser.add_argument(
        "--root",
        action="append",
        default=[],
        help="Allowed folder root (repeatable). Defaults to ./sandbox.",
    )
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:1234/v1",
        help="OpenAI-compatible server URL (default: LM Studio http://127.0.0.1:1234/v1).",
    )
    parser.add_argument(
        "--model",
        default="local-model",
        help="Model identifier loaded in LM Studio / Ollama.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Plan file operations without writing any changes.",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Auto-approve mutating actions inside allowed roots (use with care).",
    )
    parser.add_argument(
        "--no-think",
        action="store_true",
        help="Pass reasoning_effort='none' to disable thinking overhead for faster tool loops.",
    )
    parser.add_argument(
        "--seed-sandbox",
        action="store_true",
        help="Create or reset ./sandbox with deterministic sample files and exit.",
    )
    parser.add_argument(
        "--undo",
        action="store_true",
        help="Revert the most recent executed file-management run from .local_agent_history.json.",
    )
    parser.add_argument(
        "--history-file",
        default=".local_agent_history.json",
        help="Path to the reversible undo history JSON file.",
    )
    parser.add_argument(
        "--recipe",
        default=None,
        help="Run a saved playbook from ./recipes/<name>.md (e.g. clean-downloads, receipt-rollup).",
    )
    parser.add_argument(
        "--list-recipes",
        action="store_true",
        help="List available saved recipes in ./recipes and exit.",
    )
    parser.add_argument(
        "--recipes-dir",
        default=None,
        help="Optional custom directory for Markdown recipe playbooks.",
    )
    args = parser.parse_args()

    recipes_dir = Path(args.recipes_dir).expanduser().resolve() if args.recipes_dir else None
    if args.list_recipes:
        recs = list_recipes(recipes_dir)
        if not recs:
            console.print("[yellow]No recipes found.[/yellow]")
            return
        table = Table(title="Available Recipes", border_style="cyan")
        table.add_column("Name", style="bold")
        table.add_column("Title")
        table.add_column("File", style="dim")
        for r in recs:
            table.add_row(r.name, r.title, str(r.path.name))
        console.print(table)
        return

    history_path = Path(args.history_file).expanduser().resolve()
    if args.undo:
        _handle_undo(history_path, dry_run=args.dry_run, auto_yes=args.yes)
        return

    roots = [Path(r) for r in args.root] if args.root else [Path.cwd() / "sandbox"]
    if args.seed_sandbox:
        target = seed_sandbox(roots[0], reset=True)
        console.print(f"[green]Seeded sandbox at:[/green] {target}")
        return

    cfg = AgentConfig(
        base_url=args.base_url,
        model=args.model,
        allowed_roots=roots,
        dry_run=args.dry_run,
        auto_approve=args.yes,
        enable_thinking=False if args.no_think else None,
        history_file=history_path,
    )
    agent = LocalAgent(cfg, batch_approval_callback=_confirm_batch)

    def run_once(text: str, *, keep_history: bool = False) -> None:
        try:
            res = agent.run(text, keep_history=keep_history)
        except Exception as exc:
            resp = getattr(exc, "response", None)
            detail = getattr(resp, "text", None) or str(exc)
            console.print(
                Panel(
                    f"{type(exc).__name__}: {detail[:800]}",
                    title="[red]Request Error[/red]",
                    border_style="red",
                )
            )
            return
        for tc in res.tool_calls:
            tag = "[green]OK[/green]" if tc.ok else "[red]ERR[/red]"
            console.print(f"  step {tc.step} {tag} {tc.tool_name}({tc.arguments})")
        undo_hint = (
            "  |  undo ready (`/undo`)" if res.recorded_mutations > 0 else ""
        )
        think_mode = (
            "no-think"
            if cfg.enable_thinking is False
            else ("thinking" if cfg.enable_thinking is True else "default")
        )
        console.print(
            Panel(
                res.final_answer,
                title=(
                    f"Answer [{think_mode}]  |  {res.steps} steps  |  {res.total_latency_s}s  |  "
                    f"{res.avg_tok_per_s} tok/s  |  {len(res.tool_calls)} tool calls{undo_hint}"
                ),
                border_style="cyan",
            )
        )

    if args.recipe:
        rec = load_recipe(args.recipe, recipes_dir=recipes_dir, extra_instructions=args.prompt or "")
        console.print(f"[cyan]Running recipe:[/cyan] [bold]{rec.name}[/bold] ({rec.title})")
        run_once(rec.prompt, keep_history=False)
        return

    if args.prompt:
        run_once(args.prompt, keep_history=False)
        return

    def _mode_label() -> str:
        if cfg.enable_thinking is False:
            return "no-think"
        if cfg.enable_thinking is True:
            return "thinking"
        return "default"

    console.print(
        Panel(
            f"Allowed roots: {', '.join(str(r) for r in cfg.allowed_roots)}\n"
            f"Server: {cfg.base_url}  |  Model: {cfg.model}  |  Mode: {_mode_label()}  |  Dry-run: {cfg.dry_run}\n"
            "Multi-turn memory is ON. Commands: [bold]/recipes[/bold], [bold]/run <name>[/bold], "
            "[bold]/think[/bold] [on|off], [bold]/clear[/bold], [bold]/undo[/bold], [bold]/help[/bold], [bold]exit[/bold]",
            title="[bold cyan]local-agent[/bold cyan]",
        )
    )
    while True:
        try:
            line = console.input(f"[bold green]({_mode_label()}) > [/bold green]").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not line:
            continue
        lower = line.lower()
        if lower in {"exit", "quit", "/exit", "/quit"}:
            break
        if lower == "/help":
            console.print(
                "  [bold]/recipes[/bold]          List saved recipe playbooks in ./recipes\n"
                "  [bold]/run <name> [msg][/bold] Run a saved recipe (with optional extra notes)\n"
                "  [bold]/think[/bold]            Toggle thinking mode on/off\n"
                "  [bold]/think on|off[/bold]     Explicitly enable or disable thinking mode\n"
                "  [bold]/think <prompt>[/bold]   Run a single prompt with thinking ON, then restore previous mode\n"
                "  [bold]/clear[/bold]            Clear multi-turn conversation memory\n"
                "  [bold]/undo[/bold]             Preview and revert the last executed file run\n"
                "  [bold]exit[/bold]              Quit interactive session"
            )
            continue
        if lower == "/recipes":
            recs = list_recipes(recipes_dir)
            if not recs:
                console.print("[yellow]No recipes found.[/yellow]")
            else:
                for r in recs:
                    console.print(f"  [bold cyan]{r.name}[/bold cyan] — {r.title}")
            continue
        if lower.startswith("/run "):
            parts = line[5:].strip().split(None, 1)
            if not parts:
                console.print("[yellow]Usage: /run <recipe-name> [optional extra instructions][/yellow]")
                continue
            rname = parts[0]
            extra = parts[1] if len(parts) > 1 else ""
            try:
                rec = load_recipe(rname, recipes_dir=recipes_dir, extra_instructions=extra)
            except FileNotFoundError as exc:
                console.print(f"[red]{exc}[/red]")
                continue
            console.print(f"[cyan]Running recipe:[/cyan] [bold]{rec.name}[/bold] ({rec.title})")
            run_once(rec.prompt, keep_history=True)
            continue
        if lower == "/clear":
            agent.reset_conversation()
            console.print("[cyan]Conversation memory cleared.[/cyan]")
            continue
        if lower == "/undo":
            _handle_undo(history_path, dry_run=args.dry_run, auto_yes=args.yes)
            continue
        if lower == "/think":
            new_state = True if cfg.enable_thinking is not True else False
            agent.set_thinking(new_state)
            console.print(f"[cyan]Reasoning mode set to:[/cyan] [bold]{_mode_label()}[/bold]")
            continue
        if lower.startswith("/think "):
            rest = line[7:].strip()
            if rest.lower() in {"on", "true"}:
                agent.set_thinking(True)
                console.print("[cyan]Reasoning mode set to:[/cyan] [bold]thinking[/bold]")
                continue
            if rest.lower() in {"off", "false", "none"}:
                agent.set_thinking(False)
                console.print("[cyan]Reasoning mode set to:[/cyan] [bold]no-think[/bold]")
                continue
            # One-shot thinking prompt, then restore previous setting
            prev = cfg.enable_thinking
            agent.set_thinking(True)
            try:
                run_once(rest, keep_history=True)
            finally:
                agent.set_thinking(prev)
            continue

        run_once(line, keep_history=True)


if __name__ == "__main__":
    main()

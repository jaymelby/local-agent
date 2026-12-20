from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(slots=True)
class Recipe:
    name: str
    title: str
    prompt: str
    path: Path


def default_recipes_dir() -> Path:
    cwd_recipes = Path.cwd() / "recipes"
    if cwd_recipes.is_dir():
        return cwd_recipes.resolve()
    # Fallback to repo root when invoked via installed entrypoint
    pkg_root_recipes = Path(__file__).resolve().parents[2] / "recipes"
    return pkg_root_recipes.resolve()


def _parse_recipe_file(path: Path) -> Recipe:
    raw = path.read_text(encoding="utf-8").strip()
    lines = raw.splitlines()
    title = path.stem.replace("-", " ").title()
    body_lines = lines
    if lines and lines[0].startswith("#"):
        title = lines[0].lstrip("#").strip()
        body_lines = lines[1:]
    prompt = "\n".join(body_lines).strip()
    return Recipe(name=path.stem, title=title, prompt=prompt, path=path)


def list_recipes(recipes_dir: Path | None = None) -> list[Recipe]:
    directory = (recipes_dir or default_recipes_dir()).resolve()
    if not directory.is_dir():
        return []
    return [_parse_recipe_file(p) for p in sorted(directory.glob("*.md"))]


def load_recipe(
    name: str,
    *,
    recipes_dir: Path | None = None,
    extra_instructions: str = "",
) -> Recipe:
    clean = name.strip().removesuffix(".md")
    directory = (recipes_dir or default_recipes_dir()).resolve()
    candidate = directory / f"{clean}.md"
    if not candidate.is_file():
        available = ", ".join(r.name for r in list_recipes(directory)) or "(none)"
        raise FileNotFoundError(f"Recipe '{name}' not found in {directory}. Available: {available}")
    recipe = _parse_recipe_file(candidate)
    if extra_instructions.strip():
        recipe = Recipe(
            name=recipe.name,
            title=recipe.title,
            prompt=f"{recipe.prompt}\n\nAdditional instructions from user:\n{extra_instructions.strip()}",
            path=recipe.path,
        )
    return recipe

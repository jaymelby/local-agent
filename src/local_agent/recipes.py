from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from send2trash import send2trash

_SLUGS_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,48}$")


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
    pkg_root_recipes = Path(__file__).resolve().parents[2] / "recipes"
    return pkg_root_recipes.resolve()


def normalize_recipe_name(name: str) -> str:
    slug = name.strip().lower().removesuffix(".md")
    slug = re.sub(r"[\s]+", "-", slug)
    if not _SLUGS_RE.match(slug):
        raise ValueError(
            "Recipe name must start with a letter/digit and use only lowercase letters, digits, '-' or '_' (max 49 chars)."
        )
    return slug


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
    clean = normalize_recipe_name(name)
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


def save_recipe(
    name: str,
    title: str,
    prompt: str,
    *,
    recipes_dir: Path | None = None,
) -> Recipe:
    slug = normalize_recipe_name(name)
    clean_title = title.strip() or slug.replace("-", " ").title()
    clean_prompt = prompt.strip()
    if not clean_prompt:
        raise ValueError("Recipe prompt cannot be empty.")
    directory = (recipes_dir or default_recipes_dir()).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    target = (directory / f"{slug}.md").resolve()
    if target.parent != directory:
        raise ValueError("Invalid recipe path.")
    content = f"# {clean_title}\n\n{clean_prompt}\n"
    target.write_text(content, encoding="utf-8")
    return _parse_recipe_file(target)


def delete_recipe(name: str, *, recipes_dir: Path | None = None) -> bool:
    slug = normalize_recipe_name(name)
    directory = (recipes_dir or default_recipes_dir()).resolve()
    target = (directory / f"{slug}.md").resolve()
    if target.parent != directory or not target.is_file():
        raise FileNotFoundError(f"Recipe '{name}' not found.")
    send2trash(str(target))
    return True

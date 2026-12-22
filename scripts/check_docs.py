"""Check the docs against the live model list. No network, no dependencies.

    curl -s https://api.electronhub.ai/v1/models -o models.json
    python scripts/check_docs.py models.json

Lists model ids that are not live, broken JSON, broken internal links, Anthropic SDK
samples with a /v1 base URL, and JavaScript, Python and JSON samples that do not parse.
JavaScript needs `node` on PATH.
"""

import ast
import json
import re
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Dated entries: they name what was live then.
HISTORY = {"CHANGELOG.mdx"}

# `model` fields and flags: any value is a model id.
MODEL_FIELD = re.compile(
    r"""(?<![\w.])["']?(?:model|ANTHROPIC_\w*MODEL)["']?\s*[:=]\s*(?:[\w']+\s*=\s*)?["']([^"'\s]+)["']|-F "?model="?([\w.:@/-]+)"""
)
# Anything quoted or in backticks that starts like a model id.
FAMILY = re.compile(
    r"""["'`]((?:gpt|claude|gemini|gemma|dall-e|flux|deepseek|qwen|glm|kimi|grok|llama|mistral|minimax|mimo|muse|sdxl"""
    r"""|seedream|nano-banana|midjourney|veo|sora|kling|whisper|deepgram|distil-whisper|text-embedding|text-moderation"""
    r"""|omni-moderation|tts|kokoro|elevenlabs|playai|microsoft-tts|melotts|dia|o[134])(?:-[\w.:@-]+|\d[\w.:@-]*)?)["'`]""",
    re.I,
)
# Stand-ins in samples: `...`, `auto/<policy-id>`, `<provider-id>/kimi-k2.6`, `VIDEO_MODEL_ID`, `model-a`.
PLACEHOLDER = re.compile(r"[<>]|^\.+$|^[A-Z_]+$|^model-[a-z]$|^Other$")
VARIANT = re.compile(r":(?:nitro|floor|exacto|reasoning-exclude|none|minimal|low|medium|high|xhigh|max)$")
LINK = re.compile(r"""(?:\]\(|href=")(/[^)"\s]*|#[^)"\s]+)""")
FENCE = re.compile(r"^([ \t]*)```(\w+)?[^\n]*\n(.*?)^[ \t]*```[ \t]*$", re.M | re.S)


def live_ids(path):
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return {m["id"] for m in raw["data"]}


def bare(model):
    while VARIANT.search(model):
        model = VARIANT.sub("", model)
    return model


def dead_models(text, live):
    for number, line in enumerate(text.splitlines(), 1):
        found = {a or b for a, b in MODEL_FIELD.findall(line)} | set(FAMILY.findall(line))
        for model in sorted(found):
            if PLACEHOLDER.search(model):
                continue
            if any(bare(part) not in live for part in model.split("@")):
                yield number, model


def slug(heading):
    heading = re.sub(r"[`*]|\[|\]\([^)]*\)", "", heading).strip().lower()
    return re.sub(r"\s+", "-", re.sub(r"[^\w\s-]", "", heading))


def anchors(text):
    return {slug(h) for h in re.findall(r"^#{1,6}\s+(.+)$", text, re.M)}


def broken_links(page, text):
    for target in LINK.findall(text):
        path, _, anchor = target.partition("#")
        dest = page if not path else ROOT / f"{path.strip('/')}.mdx"
        if not dest.exists():
            if not (ROOT / path.strip("/")).is_file():
                yield target
        elif anchor and anchor not in anchors(dest.read_text(encoding="utf-8")):
            yield target


def js_error(code):
    # A sample may show an object on its own, use top-level await, or both `import` and `require`.
    stripped = re.sub(r"^\s*//.*$", "", code, flags=re.M).strip()
    if stripped.startswith("{"):
        code = "\n".join(f"({part.strip()});" for part in re.split(r"(?<=^\})\s*\n\s*(?=\{)", stripped, flags=re.M))
    with tempfile.TemporaryDirectory() as tmp:
        file = Path(tmp, "sample.mjs")
        file.write_text(code, encoding="utf-8")
        run = subprocess.run(["node", "--check", str(file)], capture_output=True, text=True, encoding="utf-8")
    return "" if run.returncode == 0 else next((x for x in run.stderr.splitlines() if "Error" in x), "syntax error")


def sample_errors(text):
    for match in FENCE.finditer(text):
        lang, code = (match[2] or "").lower(), textwrap.dedent(match[3])
        line = text.count("\n", 0, match.start()) + 1
        try:
            if lang == "python":
                compile(code, "sample", "exec", ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
            elif lang == "json":
                json.loads(code)
            elif lang in ("javascript", "typescript"):
                error = js_error(code)
                if error:
                    yield line, f"{lang}: {error}"
        except ValueError as error:
            yield line, f"{lang}: {error}"
        except SyntaxError as error:
            yield line, f"{lang}: {error.msg} (sample line {error.lineno})"


def main():
    live = live_ids(sys.argv[1])
    problems = []

    config = json.loads((ROOT / "mint.json").read_text(encoding="utf-8"))
    openapi = json.loads((ROOT / "api-reference/openapi.json").read_text(encoding="utf-8"))

    def pages(items):
        for item in items:
            if isinstance(item, str):
                yield item
            else:
                yield from pages(item["pages"])

    for page in pages(config["navigation"]):
        if not (ROOT / f"{page}.mdx").exists():
            problems.append(f"mint.json: no page {page}")

    for file in [*sorted(ROOT.rglob("*.mdx")), ROOT / "api-reference/openapi.json"]:
        name = file.relative_to(ROOT).as_posix()
        if name in HISTORY or "node_modules" in name:
            continue
        text = file.read_text(encoding="utf-8")
        problems += [f"{name}:{n}: model is not live: {m}" for n, m in dead_models(text, live)]
        if file.suffix != ".mdx":
            continue
        problems += [f"{name}: broken link {t}" for t in broken_links(file, text)]
        problems += [f"{name}:{n}: {e}" for n, e in sample_errors(text)]
        for client in re.findall(r"Anthropic\(\s*\{?[^)]*\)", text):
            if "electronhub.ai/v1" in client:
                problems.append(f"{name}: Anthropic SDK base URL must not end in /v1")
        route = re.search(r"^openapi: ['\"](\w+) (\S+)['\"]", text, re.M)
        if route and route[1].lower() not in openapi["paths"].get(route[2], {}):
            problems.append(f"{name}: {route[1]} {route[2]} is not in openapi.json")

    print("\n".join(problems) or "docs ok")
    return bool(problems)


if __name__ == "__main__":
    sys.exit(main())

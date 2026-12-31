"""Fix the Category schemas a save cannot move to the layout of core 0.55.0.

Source: world.opensemantic.core v0.54.1 (commit a90b8c4, 2026-03-20)
Target: world.opensemantic.core v0.55.0 (commit 3010066, 2026-03-20)

In v0.55.0 Category:Category inherits from CharacteristicType
(Category:OSWffe74f291d354037b318c422591c5023) instead of Category:Entity. A
save in the form editor or with osw-python therefore generates the schema of a
Category page into $defs/generated, and the root keeps the hand-written schema,
which overrides the generated one. Most pages move to this layout correctly on
their next save. This migration only changes the pages where a save cannot:

  A. "default": [""] of the properties tool, input and output at the root. The
     ProcessType template (Category:OSWc11438cd6c814ed1a5a253555ee351b4) wrote it
     for an empty default before world.opensemantic.base v0.43.1, and the current
     template no longer writes it. As a root member it overrides the generated
     schema with an empty IRI. It is removed.
  B. A root @context that breaks the contract: the generated references and the
     generated object come first, every entry after the first object is manual
     (https://github.com/OpenSemanticLab/mediawiki-extensions-OpenSemanticLab/issues/57).
     Pages saved before the contract can have generated entries after the first
     object, which a save keeps as manual overrides. Those entries are removed: the
     strings the generation produces, and in the objects every mapping that equals
     the generated one. An object left empty is removed. The generated prefix is rebuilt like a
     save does. A page whose first object looks manual while a later one looks
     generated is only reported: a save would replace the first object, and
     whether it is manual needs a decision.

  C. A text in the root "title*" or "description*" of a page in the layout before
     v0.55.0 that the jsondata does not hold. A save copies both from the
     generated section, which renders them from the jsondata "label" and
     "description", so the text would be lost, typically a translation. A
     language the jsondata lacks is added to "label" or "description". The same
     language with a different text is left alone: before v0.55.0 the root was
     rendered from the jsondata on every save, so a different root text is an
     older value of a label that was changed since. A text with a replacement
     character (U+FFFD) is reported and not copied.

The jsonschema and, for case C, the jsondata slot are written. $defs/generated is
not regenerated: that happens on the next save of each page.

Pages are listed from the page table, not via SMW, so none is missed.

Case B renders the schema templates and requires osw-python with
apply_generated_jsonld_context and with list rendering like Handlebars.js
(https://github.com/OpenSemanticLab/osw-python/pull/252). A page whose template
does not render valid JSON is reported as an error and gets no case B change.

Usage:
    # Dry-run (default)
    python scripts/migrations/migrate_world.opensemantic.core_0.54.1-a90b8c4_to_0.55.0-3010066.py

    # Execute
    python scripts/migrations/migrate_world.opensemantic.core_0.54.1-a90b8c4_to_0.55.0-3010066.py --execute

    # Target a specific wiki
    python scripts/migrations/migrate_world.opensemantic.core_0.54.1-a90b8c4_to_0.55.0-3010066.py -d <domain> --cred-file path/to/accounts.pwd.yaml
"""

import copy
import json
import sys
from typing import Any, Dict, List, Optional, Tuple

from migration_base import run_migration

from osw.core import (
    SCHEMA_DEF_KEY,
    SCHEMA_GEN_DEF_KEY,
    apply_generated_jsonld_context,
    collect_category_template_titles,
)
from osw.utils.oold import escape_json_strings
from osw.utils.templates import (
    compile_handlebars_template,
    eval_compiled_handlebars_template,
)
from osw.wtsite import WtPage, WtSite

DEFAULT_CATEGORIES: List[str] = []

DEFAULT_COMMENT = (
    "Fix root schema members a save cannot migrate (core v0.54.1 -> v0.55.0)"
)

# properties for which the ProcessType template wrote "default": [""]
PROCESS_TYPE_PROPERTIES = ("tool", "input", "output")


def list_category_pages(wtsite: WtSite) -> List[str]:
    """Titles of all pages in the Category namespace, from the page table."""
    return [p.name for p in wtsite.mw_site.allpages(namespace=14)]


class _TemplateCache:
    """Compiled schema templates and template lists, shared by all pages."""

    def __init__(self, wtsite: WtSite):
        self.wtsite = wtsite
        self.pages: Dict[str, Any] = {}
        self.templates: Dict[str, Any] = {}
        self.titles: Dict[Tuple[str, ...], List[str]] = {}

    def get_pages(self, titles: List[str]) -> list:
        missing = [t for t in titles if t not in self.pages]
        if missing:
            for page in self.wtsite.get_page(
                WtSite.GetPageParam(titles=missing)
            ).pages:
                self.pages[page.title] = page
        return [self.pages[t] for t in titles if t in self.pages]

    def template_titles(self, meta_categories: List[str]) -> List[str]:
        key = tuple(meta_categories)
        if key not in self.titles:
            self.titles[key] = collect_category_template_titles(
                self.get_pages, meta_categories
            )
        return self.titles[key]

    def template(self, title: str):
        if title not in self.templates:
            pages = self.get_pages([title])
            text = pages[0].get_slot_content("schema_template") if pages else None
            self.templates[title] = compile_handlebars_template(text) if text else None
        return self.templates[title]


_cache: Optional[_TemplateCache] = None


def generated_contexts(cache: _TemplateCache, page_title: str, jsondata: dict) -> list:
    """The @context of every schema template, as the form editor renders them.

    Raises when a template does not render valid JSON.
    """
    meta_categories = jsondata.get("type") or ["Category:Category"]
    if isinstance(meta_categories, str):
        meta_categories = [meta_categories]
    contexts = []
    for title in cache.template_titles(meta_categories):
        template = cache.template(title)
        if template is None:
            continue
        rendered = eval_compiled_handlebars_template(
            template,
            escape_json_strings(copy.deepcopy(jsondata)),
            {"_page_title": page_title, "_current_subject_": page_title},
        )
        context = json.loads(rendered).get("@context")
        if context:
            contexts.append(context)
    return contexts


def remove_process_type_default(schema: dict) -> List[str]:
    """Case A. Returns the properties whose empty default was removed."""
    removed = []
    root_props = schema.get("properties") or {}
    for name in PROCESS_TYPE_PROPERTIES:
        definition = root_props.get(name)
        if isinstance(definition, dict) and definition.get("default") == [""]:
            del definition["default"]
            removed.append(name)
            if not definition:
                del root_props[name]
    return removed


def _generated_like(entry, references: list, generated_object: dict) -> bool:
    if isinstance(entry, str):
        return entry in references
    if isinstance(entry, dict):
        return all(
            key in generated_object and generated_object[key] == value
            for key, value in entry.items()
        )
    return False


def rebuild_context(schema: dict, contexts: list) -> Tuple[Optional[list], bool]:
    """Case B. Returns the cleaned @context, or None when a save writes the same,
    and whether the first object looks manual and the page needs a decision."""
    saved = copy.deepcopy(schema)
    apply_generated_jsonld_context(saved, contexts, had_generated_section=True)
    result = saved["@context"]
    prefix_end = next(i for i, e in enumerate(result) if isinstance(e, dict)) + 1
    references = [e for e in result[: prefix_end - 1]]
    generated_object = result[prefix_end - 1]
    tail = result[prefix_end:]

    existing = schema.get("@context")
    entries = existing if isinstance(existing, list) else [existing]
    first = next((e for e in entries if isinstance(e, dict)), None)
    manual_first = bool(first) and not _generated_like(
        first, references, generated_object
    )
    if manual_first and any(
        isinstance(e, dict) and e and _generated_like(e, references, generated_object)
        for e in tail
    ):
        return None, True

    cleaned = []
    for entry in tail:
        if isinstance(entry, str) and entry in references:
            continue
        if isinstance(entry, dict):
            entry = {
                key: value
                for key, value in entry.items()
                if not (key in generated_object and generated_object[key] == value)
            }
            if not entry:
                continue
        cleaned.append(entry)
    if cleaned == tail:
        return None, False
    return result[:prefix_end] + cleaned, False


def _describe(entries: list) -> str:
    return "[" + ", ".join(
        e.split("/wiki/")[-1].split("?")[0] if isinstance(e, str) else
        "{" + ", ".join(sorted(e)[:4]) + (", ..." if len(e) > 4 else "") + "}"
        for e in entries
    ) + "]"


def keep_root_texts(schema: dict, jsondata: dict) -> Tuple[List[str], List[str]]:
    """Case C. Returns the texts added to the jsondata and the ones to decide."""
    added, decide = [], []
    for star, field in (("title*", "label"), ("description*", "description")):
        root = schema.get(star)
        if not isinstance(root, dict):
            continue
        entries = jsondata.get(field)
        if not isinstance(entries, list):
            continue
        have = {e.get("lang", "en"): e.get("text") for e in entries if isinstance(e, dict)}
        for lang, text in root.items():
            if not text or not isinstance(text, str) or have.get(lang) == text:
                continue
            if "\ufffd" in text:
                decide.append(f"{star}.{lang} has a damaged character: {text!r}")
            elif lang not in have:
                entries.append({"text": text, "lang": lang})
                added.append(f"{field} {lang}: {text!r}")
    return added, decide


def migrate_page(page: WtPage, page_title: str, wtsite: WtSite) -> bool:
    """Apply cases A, B and C. Returns True if the page was modified."""
    global _cache
    if _cache is None or _cache.wtsite is not wtsite:
        _cache = _TemplateCache(wtsite)

    schema = page.get_slot_content("jsonschema")
    if not isinstance(schema, dict):
        return False
    changed = False

    removed = remove_process_type_default(schema)
    if removed:
        print(f'  A: removed "default": [""] of {", ".join(removed)}')
        changed = True

    has_generated = isinstance(
        (schema.get(SCHEMA_DEF_KEY) or {}).get(SCHEMA_GEN_DEF_KEY), dict
    )
    context = schema.get("@context")
    entries = context if isinstance(context, list) else []
    first = next((i for i, e in enumerate(entries) if isinstance(e, dict)), None)
    # only entries after the first object can break the contract, and a page
    # without a generated section gets its generated prefix on the next save
    if has_generated and first is not None and first + 1 < len(entries):
        jsondata = page.get_slot_content("jsondata")
        if isinstance(jsondata, dict):
            rebuilt, decide = rebuild_context(
                schema, generated_contexts(_cache, page_title, jsondata)
            )
            if decide:
                print(f"  DECIDE: first @context object looks manual {_describe(entries)}")
            elif rebuilt is not None:
                print(f"  B: @context {_describe(entries)}")
                print(f"     ->       {_describe(rebuilt)}")
                schema["@context"] = rebuilt
                changed = True

    jsondata_changed = False
    if not has_generated:
        jsondata = page.get_slot_content("jsondata")
        if isinstance(jsondata, dict):
            added, decide = keep_root_texts(schema, jsondata)
            for text in added:
                print(f"  C: added to {text}")
            for text in decide:
                print(f"  DECIDE: {text}")
            if added:
                page.set_slot_content("jsondata", jsondata)
                jsondata_changed = True

    if changed:
        page.set_slot_content("jsonschema", schema)
    return changed or jsondata_changed


if __name__ == "__main__":
    sys.exit(run_migration(
        description=__doc__.split("\n")[0],
        default_categories=DEFAULT_CATEGORIES,
        default_comment=DEFAULT_COMMENT,
        migrate_page=migrate_page,
        list_pages=list_category_pages,
    ))
